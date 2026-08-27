"""Phase 4: Dossiers, Aufgaben, Referenzwerte, Entscheidungen.

Prueft die Punkte aus Paragraph 10 bis 12 des Projektauftrags.
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import aufgaben
import db
import dossier
import konfig
import regeln
import web
from regeln import Herkunft, Objekt


def lade() -> konfig.Konfig:
    return konfig.lade("config.toml")


class _Grundlage(unittest.TestCase):
    """Eine Ablage mit einem vollstaendigen Objekt und einem Termin."""

    def setUp(self) -> None:
        self.k = lade()
        self.verzeichnis = tempfile.TemporaryDirectory()
        self.ablage = db.Ablage(Path(self.verzeichnis.name) / "t.sqlite3")
        self.regelstand_id, _ = self.ablage.regelstand_sichern(self.k.regelstand())
        self.heute = date(2026, 9, 1)
        self.termin = self.heute + timedelta(days=20)
        self.objekt_id = self._objekt_anlegen()

    def tearDown(self) -> None:
        self.ablage.schliessen()
        self.verzeichnis.cleanup()

    def _objekt_anlegen(self, **zusatz) -> int:
        felder = {
            "aktenzeichen": "24 K 291/24", "land": "sachsen", "ort": "Chemnitz",
            "objektart": "Eigentumswohnung", "verkehrswert": 44000.0, "flaeche": 44.25,
            "wohnungseigentum": True, "gericht": "AG Chemnitz", "denkmal": True,
            "ist_miete": 2544.0, "einwohner": 247252,
            "zustandstext": "Die Wohnung ist im Dachgeschoss gelegen und vermietet.",
            "gutachtenzitat": "aktuelle netto Jahresmiete 2.544 € p.a.",
        }
        felder.update(zusatz)
        quellen = {f: Herkunft.GUTACHTEN.value for f in felder
                   if f not in ("aktenzeichen", "land")}
        quellen["einwohner"] = Herkunft.AMTLICH.value
        objekt_id, _ = self.ablage.objekt_sichern(felder, quellen)

        objekt = Objekt(
            aktenzeichen="24 K 291/24", land="sachsen", ort="Chemnitz",
            objektart="Eigentumswohnung", verkehrswert=44000.0, flaeche=44.25,
            wohnungseigentum=True, denkmal=True, ist_miete_jahr=2544.0,
            einwohner=247252, hausgeld_monat=felder.get("hausgeld"),
            quellen={f: Herkunft(v) for f, v in quellen.items()},
        )
        # Marktuntergrenze so, dass B.9a haelt - sonst waere das Objekt
        # abgelehnt und erzeugte gar keine Aufgaben.
        bewertung = regeln.bewerte(objekt, self.k, marktuntergrenze=5.50,
                                   marktuntergrenze_belegt=True)
        self.ablage.bewertung_sichern(objekt_id, bewertung, self.regelstand_id)
        with self.ablage.schreiben() as verbindung:
            verbindung.execute(
                "INSERT OR IGNORE INTO termin (objekt_id, datum, gericht) VALUES (?,?,?)",
                (objekt_id, self.termin.isoformat(), "AG Chemnitz"),
            )
        return objekt_id


# ---------------------------------------------------------------------------
#  Paragraph 11 - Aufgaben mit Fristen
# ---------------------------------------------------------------------------


class TestAufgabenFortschreibung(_Grundlage):
    def test_aktualisieren_leitet_aufgaben_aus_terminen_ab(self) -> None:
        anzahl = aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        self.assertGreater(anzahl, 0)
        titel = [z["titel"] for z in self.ablage.alle("SELECT titel FROM aufgabe")]
        self.assertTrue(any(t.startswith("Amtsgericht anrufen") for t in titel))
        self.assertTrue(any(t.startswith("Akteneinsicht") for t in titel))

    def test_zweiter_lauf_verdoppelt_nichts(self) -> None:
        aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        vorher = self.ablage.wert("SELECT count(*) FROM aufgabe")
        self.assertEqual(aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute), 0)
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM aufgabe"), vorher)

    def test_akteneinsicht_abhaken_erzeugt_die_folgeaufgabe(self) -> None:
        """Paragraph 11: Akteneinsicht erledigt -> WEG-Protokolle anfordern, + 2 Tage."""
        aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        akte = self.ablage.eine(
            "SELECT id FROM aufgabe WHERE titel LIKE 'Akteneinsicht%'")
        self.assertIsNotNone(akte)

        self.assertTrue(aufgaben.erledige(self.ablage, akte["id"], self.k, heute=self.heute))

        weg = self.ablage.eine(
            "SELECT * FROM aufgabe WHERE titel LIKE 'WEG-Protokolle%'")
        self.assertIsNotNone(weg, "Die Folgeaufgabe fehlt.")
        self.assertEqual(weg["faellig"], (self.heute + timedelta(days=2)).isoformat())

    def test_abhaken_setzt_die_merkmale_am_objekt(self) -> None:
        aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        akte = self.ablage.eine("SELECT id FROM aufgabe WHERE titel LIKE 'Akteneinsicht%'")
        aufgaben.erledige(self.ablage, akte["id"], self.k, heute=self.heute)

        zeile = self.ablage.eine(
            "SELECT gutachten_gelesen, akteneinsicht_am, quelle_je_feld"
            "  FROM objekt WHERE id = ?", self.objekt_id)
        self.assertTrue(zeile["gutachten_gelesen"])
        self.assertEqual(zeile["akteneinsicht_am"], self.heute.isoformat())
        self.assertEqual(json.loads(zeile["quelle_je_feld"])["gutachten_gelesen"],
                         "handeintrag")

    def test_gelesenes_gutachten_erzeugt_keine_neue_akteneinsicht(self) -> None:
        aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        akte = self.ablage.eine("SELECT id FROM aufgabe WHERE titel LIKE 'Akteneinsicht%'")
        aufgaben.erledige(self.ablage, akte["id"], self.k, heute=self.heute)
        aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        offen = self.ablage.alle(
            "SELECT id FROM aufgabe WHERE titel LIKE 'Akteneinsicht%' AND status = 'offen'")
        self.assertEqual(offen, [])

    def test_wieder_oeffnen(self) -> None:
        aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        eine = self.ablage.eine("SELECT id FROM aufgabe LIMIT 1")
        aufgaben.erledige(self.ablage, eine["id"], self.k, heute=self.heute)
        self.assertTrue(aufgaben.oeffne(self.ablage, eine["id"]))
        zeile = self.ablage.eine("SELECT status, erledigt_am FROM aufgabe WHERE id = ?",
                                 eine["id"])
        self.assertEqual(zeile["status"], "offen")
        self.assertIsNone(zeile["erledigt_am"])

    def test_abgelehntes_objekt_erzeugt_keine_aufgaben(self) -> None:
        """Bei rund 800 Terminen taeglich waere die Liste sonst unbrauchbar.
        Eine Fahrt zum Amtsgericht rechtfertigt ein abgelehntes Objekt nicht."""
        liste = aufgaben.erzeuge(
            self.k, objekt={"aktenzeichen": "X 1/25", "ort": "Chemnitz"},
            status="abgelehnt", termin=self.termin.isoformat(), heute=self.heute)
        self.assertEqual(liste, [])

    def test_unvollstaendiges_objekt_erzeugt_sehr_wohl_aufgaben(self) -> None:
        """Eine Luecke ist kein Nein - und die Akteneinsicht schliesst sie."""
        liste = aufgaben.erzeuge(
            self.k, objekt={"aktenzeichen": "X 2/25", "ort": "Chemnitz"},
            status="unvollstaendig", termin=self.termin.isoformat(), heute=self.heute)
        self.assertTrue(any(a["titel"].startswith("Akteneinsicht") for a in liste))

    def test_die_erlaubten_status_stehen_in_der_konfiguration(self) -> None:
        erlaubt = self.k("aufgaben.nur_fuer_status")
        self.assertIn("unvollstaendig", erlaubt)
        self.assertNotIn("abgelehnt", erlaubt)

    def test_unbekannte_aufgabe_stuerzt_nicht_ab(self) -> None:
        self.assertFalse(aufgaben.erledige(self.ablage, 99999, self.k))
        self.assertFalse(aufgaben.oeffne(self.ablage, 99999))


# ---------------------------------------------------------------------------
#  Paragraph 12 - Entscheidungen und Referenzwerte
# ---------------------------------------------------------------------------


class TestEntscheidungen(_Grundlage):
    def test_entscheidung_wird_festgehalten(self) -> None:
        self.ablage.entscheidung_sichern(
            thema="B.1 Hausgeldgrenze", entscheidung="Bleibt Warnflagge",
            begruendung="Die Regel lehnt sonst das ganze Segment ab.",
            betroffene_regeln="B.1",
        )
        zeile = self.ablage.eine("SELECT * FROM entscheidung ORDER BY id DESC LIMIT 1")
        self.assertEqual(zeile["thema"], "B.1 Hausgeldgrenze")
        self.assertEqual(zeile["betroffene_regeln"], "B.1")
        self.assertEqual(zeile["datum"], date.today().isoformat())

    def test_entscheidungen_werden_nur_ergaenzt(self) -> None:
        self.ablage.entscheidung_sichern(thema="B.1", entscheidung="erste")
        self.ablage.entscheidung_sichern(thema="B.1", entscheidung="zweite")
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM entscheidung"), 2)


class TestReferenzwerte(_Grundlage):
    def test_belegter_wert_ist_als_solcher_erkennbar(self) -> None:
        self.ablage.referenz_miete_sichern(
            ort="Plauen", unterer_rand=4.20, quelle="Mietspiegel 2024",
            stand="2024-01-01", ist_belegt=True)
        self.assertEqual(self.ablage.marktuntergrenze("Plauen"), (4.20, True, "ort"))

    def test_angenommener_wert_bleibt_unbelegt(self) -> None:
        self.ablage.referenz_miete_sichern(ort="Nirgendwo", unterer_rand=4.00,
                                           quelle="Annahme", ist_belegt=False)
        self.assertEqual(self.ablage.marktuntergrenze("Nirgendwo"), (4.00, False, "ort"))

    def test_erneutes_speichern_ersetzt_statt_zu_verdoppeln(self) -> None:
        self.ablage.referenz_miete_sichern(ort="Plauen", unterer_rand=4.20, ist_belegt=False)
        self.ablage.referenz_miete_sichern(ort="Plauen", unterer_rand=4.55, ist_belegt=True)
        self.assertEqual(self.ablage.wert(
            "SELECT count(*) FROM referenz_miete WHERE ort = 'Plauen'"), 1)
        self.assertEqual(self.ablage.marktuntergrenze("Plauen"), (4.55, True, "ort"))

    def test_hausgeldreferenz(self) -> None:
        self.ablage.referenz_hausgeld_sichern(
            ort="Chemnitz", baujahr_klasse="vor 1949", eur_je_qm=4.27,
            quelle="Verwalterauskunft", ist_belegt=True)
        zeile = self.ablage.eine("SELECT * FROM referenz_hausgeld WHERE ort = 'Chemnitz'")
        self.assertEqual(zeile["eur_je_qm"], 4.27)
        self.assertTrue(zeile["ist_belegt"])


class TestHandeintrag(_Grundlage):
    """Hausgeld, Abteilung II und die Protokolle kommen aus keinem Kanal."""

    def test_merkmal_setzen_vermerkt_die_herkunft(self) -> None:
        self.ablage.objekt_merkmal(self.objekt_id, "hausgeld", 178.50)
        zeile = self.ablage.eine(
            "SELECT hausgeld, quelle_je_feld FROM objekt WHERE id = ?", self.objekt_id)
        self.assertEqual(zeile["hausgeld"], 178.50)
        self.assertEqual(json.loads(zeile["quelle_je_feld"])["hausgeld"], "handeintrag")

    def test_leeren_entfernt_auch_die_herkunft(self) -> None:
        self.ablage.objekt_merkmal(self.objekt_id, "hausgeld", 178.50)
        self.ablage.objekt_merkmal(self.objekt_id, "hausgeld", None)
        zeile = self.ablage.eine(
            "SELECT hausgeld, quelle_je_feld FROM objekt WHERE id = ?", self.objekt_id)
        self.assertIsNone(zeile["hausgeld"])
        self.assertNotIn("hausgeld", json.loads(zeile["quelle_je_feld"]))

    def test_gesperrte_felder_lassen_sich_nicht_von_hand_setzen(self) -> None:
        """Die Einwohnerzahl kommt aus dem amtlichen Register und hat ihren
        eigenen Pflegeweg ueber gemeinden.csv. Sie von Hand zu setzen wuerde
        eine Registerangabe durch eine Erinnerung ersetzen."""
        for feld in ("einwohner", "ort", "land", "url", "zustandstext"):
            with self.subTest(feld=feld):
                with self.assertRaises(ValueError):
                    self.ablage.objekt_merkmal(self.objekt_id, feld, 1)

    def test_verkehrswert_laesst_sich_berichtigen(self) -> None:
        """Bewusste Umkehr einer frueheren Entscheidung.

        Bisher galt: der Verkehrswert kommt aus dem Kanal, nicht aus der
        Tastatur. Das hielt nicht stand. Belegt: ein Portaltext nannte
        "Verkehrswert: 12.500 EUR fuer den Miteigentumsanteil; festgesetzter
        Verkehrswert 125.000 EUR fuer das Gesamtobjekt" - das Suchmuster nahm
        den ersten Treffer, und weil ein belegter Wert nie durch einen
        schwaecher belegten ersetzt wird (Grundsatz 4), war die Zahl danach
        durch nichts mehr zu berichtigen. Auch nicht durch das Gutachten.

        Der Nutzer, der die Akte in der Hand hatte, liest den festgesetzten
        Verkehrswert schwarz auf weiss. Er muss ihn eintragen koennen.
        """
        objekt_id, _ = self.ablage.objekt_sichern(
            {"aktenzeichen": "9 K 9/26", "land": "sachsen", "verkehrswert": 12500.0},
            {"verkehrswert": "amtlich"})
        self.assertEqual(self.ablage.wert(
            "SELECT verkehrswert FROM objekt WHERE id = ?", objekt_id), 12500.0)

        # Weder das Gutachten noch ein weiterer Lauf kommen dagegen an -
        # das ist Grundsatz 4 und richtig so.
        self.ablage.objekt_sichern(
            {"aktenzeichen": "9 K 9/26", "land": "sachsen", "verkehrswert": 99999.0},
            {"verkehrswert": "trefferliste"})
        self.assertEqual(self.ablage.wert(
            "SELECT verkehrswert FROM objekt WHERE id = ?", objekt_id), 12500.0)

        # Der Mensch mit der Akte schon.
        self.ablage.objekt_merkmal(objekt_id, "verkehrswert", 125000.0)
        self.assertEqual(self.ablage.wert(
            "SELECT verkehrswert FROM objekt WHERE id = ?", objekt_id), 125000.0)

    def test_handeintrag_wird_nicht_mehr_ueberschrieben(self) -> None:
        """Der Mensch mit der Akte schlaegt das Suchmuster. Vorher stand
        GUTACHTEN ueber HAND: ein Hausgeld von 310 EUR aus der Akteneinsicht
        wurde vom naechsten PDF-Lauf mit 95 EUR ueberschrieben."""
        objekt_id, _ = self.ablage.objekt_sichern(
            {"aktenzeichen": "8 K 8/26", "land": "sachsen"}, {})
        self.ablage.objekt_merkmal(objekt_id, "hausgeld", 310.0)
        self.ablage.objekt_sichern(
            {"aktenzeichen": "8 K 8/26", "land": "sachsen", "hausgeld": 95.0},
            {"hausgeld": "gutachten"})
        self.assertEqual(self.ablage.wert(
            "SELECT hausgeld FROM objekt WHERE id = ?", objekt_id), 310.0)

    def test_hausgeld_veraendert_die_rechnung(self) -> None:
        """Vier von vier Gutachteneinsichten haben ein Objekt verschlechtert."""
        vorher = self.ablage.eine(
            "SELECT b, rendite, traegt_nicht FROM bewertung WHERE objekt_id = ?"
            " ORDER BY id DESC LIMIT 1", self.objekt_id)
        self.assertTrue(vorher["traegt_nicht"])

        self.ablage.objekt_merkmal(self.objekt_id, "hausgeld", 178.50)
        web.neu_bewerten(self.k, self.ablage, self.objekt_id)

        nachher = self.ablage.eine(
            "SELECT b, b_gerechnet, rendite, traegt_nicht FROM bewertung"
            " WHERE objekt_id = ? ORDER BY id DESC LIMIT 1", self.objekt_id)
        self.assertFalse(nachher["traegt_nicht"], "Der Stempel muss jetzt tragen.")
        self.assertIsNotNone(nachher["b_gerechnet"])
        self.assertGreater(nachher["b"], vorher["b"])
        self.assertLess(nachher["rendite"], vorher["rendite"])


# ---------------------------------------------------------------------------
#  Paragraph 10 - Dossier
# ---------------------------------------------------------------------------


class _NachgebautesModell:
    """Ein Modell, das eine vorgegebene Antwort liefert - ohne Netz."""

    def __init__(self, daten: dict) -> None:
        self.daten = daten
        self.verfuegbar = True

    def grund_der_nichtverfuegbarkeit(self) -> None:
        return None

    def frage_struktur(self, **_: object):
        from llm import Antwort
        return Antwort(daten=self.daten, text="", modell="probe", stop_reason="end_turn")


class TestFliesstext(_Grundlage):
    """Nichts hinzuerfinden - jede Aussage auf ein Feld oder ein Zitat."""

    FELDER = {"hausgeld": None, "ist_miete": 2544.0, "verkehrswert": 44000.0}
    ZITATE = {"Gutachten": "Die Wohnung ist im Dachgeschoss gelegen und vermietet."}

    def _lauf(self, daten: dict) -> dossier.Fliesstext:
        return dossier.fliesstext(self.k, _NachgebautesModell(daten),
                                  felder=self.FELDER, zitate=self.ZITATE)

    def test_beleg_auf_ein_feld_wird_uebernommen(self) -> None:
        ergebnis = self._lauf({"risiken": [
            {"aussage": "Das Hausgeld ist nicht belegt.",
             "beleg_art": "feld", "beleg": "hausgeld"}], "einordnung": []})
        self.assertEqual(len(ergebnis.risiken), 1)
        self.assertIn("Feld hausgeld", ergebnis.risiken[0][1])

    def test_woertliches_zitat_wird_uebernommen(self) -> None:
        ergebnis = self._lauf({"risiken": [
            {"aussage": "Die Einheit ist vermietet.", "beleg_art": "zitat",
             "beleg": "im Dachgeschoss gelegen und vermietet"}], "einordnung": []})
        self.assertEqual(len(ergebnis.risiken), 1)

    def test_erfundenes_feld_wird_verworfen(self) -> None:
        ergebnis = self._lauf({"risiken": [
            {"aussage": "Der Aufzug fehlt.", "beleg_art": "feld",
             "beleg": "aufzug"}], "einordnung": []})
        self.assertEqual(ergebnis.risiken, [])
        self.assertEqual(len(ergebnis.verworfen), 1)

    def test_erfundenes_zitat_wird_verworfen(self) -> None:
        ergebnis = self._lauf({"risiken": [
            {"aussage": "Es gibt Feuchteschaeden.", "beleg_art": "zitat",
             "beleg": "erhebliche Feuchteschaeden im Keller"}], "einordnung": []})
        self.assertEqual(ergebnis.risiken, [])
        self.assertIn("nicht auffindbar", ergebnis.verworfen[0])

    def test_aussage_ohne_beleg_wird_verworfen(self) -> None:
        ergebnis = self._lauf({"risiken": [
            {"aussage": "Das Objekt ist riskant.", "beleg_art": "feld",
             "beleg": ""}], "einordnung": []})
        self.assertEqual(ergebnis.risiken, [])

    def test_ohne_modell_bleibt_es_leer(self) -> None:
        ergebnis = dossier.fliesstext(self.k, None, felder=self.FELDER, zitate=self.ZITATE)
        self.assertTrue(ergebnis.leer)
        self.assertTrue(ergebnis.hinweise)


class TestDossierAblage(_Grundlage):
    def test_dateiname_ist_wiederfindbar(self) -> None:
        self.assertEqual(dossier.dateiname("24 K 291/24", "Chemnitz"),
                         "24-K-291-24-Chemnitz.md")
        self.assertEqual(dossier.dateiname("K 2/25", "Köthen"), "K-2-25-Koethen.md")

    def test_schreiben_legt_datei_und_dokument_an(self) -> None:
        ziel = Path(self.verzeichnis.name) / "berichte"
        pfad = dossier.schreibe(self.k, self.ablage, self.objekt_id, None, ziel=ziel)
        self.assertTrue(pfad.exists())
        self.assertIn("Terminsdossier", pfad.read_text(encoding="utf-8"))

        zeile = self.ablage.eine("SELECT * FROM dokument WHERE pfad = ?", str(pfad))
        self.assertIsNotNone(zeile)
        self.assertEqual(zeile["art"], "dossier")
        self.assertEqual(len(zeile["sha256"]), 64)

    def test_zweites_schreiben_verdoppelt_den_eintrag_nicht(self) -> None:
        ziel = Path(self.verzeichnis.name) / "berichte"
        dossier.schreibe(self.k, self.ablage, self.objekt_id, None, ziel=ziel)
        dossier.schreibe(self.k, self.ablage, self.objekt_id, None, ziel=ziel)
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM dokument"), 1)


class TestGebotsstaffel(_Grundlage):
    """Paragraph 10, Abschnitt 4: Gebotshoehen mal Mietansatz."""

    def test_staffel_spannt_beide_achsen(self) -> None:
        text = dossier.erzeuge(self.k, self.ablage, self.objekt_id)
        staffel = text.split("### Gebotsstaffel")[1].split("## 5 ·")[0]
        self.assertIn("Rendite je Gebot und Mietansatz", staffel)
        for ansatz in ("3,50", "5,00", "6,00"):
            self.assertIn(ansatz, staffel)

    def test_belegter_mietansatz_ist_gekennzeichnet(self) -> None:
        text = dossier.erzeuge(self.k, self.ablage, self.objekt_id)
        staffel = text.split("### Gebotsstaffel")[1].split("## 5 ·")[0]
        self.assertIn("•", staffel)
        self.assertIn("belegten", staffel)

    def test_ohne_flaeche_keine_renditestaffel(self) -> None:
        """Ohne Flaeche laesst sich der Mietansatz nicht umrechnen -
        dann wird nicht geschaetzt, sondern gesagt, dass es nicht geht."""
        self.ablage.verbindung.execute(
            "UPDATE objekt SET flaeche = NULL WHERE id = ?", (self.objekt_id,))
        self.ablage.verbindung.commit()
        text = dossier.erzeuge(self.k, self.ablage, self.objekt_id)
        self.assertIn("Ohne Wohnfläche keine Renditestaffel", text)

    def test_kassengrenze_wird_markiert(self) -> None:
        text = dossier.erzeuge(self.k, self.ablage, self.objekt_id)
        staffel = text.split("### Gebotsstaffel")[1].split("## 5 ·")[0]
        self.assertIn("**nein**", staffel, "Ein Gebot muss die Kasse reißen.")


# ---------------------------------------------------------------------------
#  Die Bedienung
# ---------------------------------------------------------------------------


class TestWebFormulare(_Grundlage):
    """Die POST-Wege der Oberflaeche, gegen einen echten Server."""

    def setUp(self) -> None:
        super().setUp()
        aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        self.server = web.starte(self.k, self.ablage, port=0)
        self.basis = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def _post(self, pfad: str, daten: dict[str, str] | None = None,
              kopf: dict[str, str] | None = None) -> tuple[int, str]:
        anfrage = urllib.request.Request(
            f"{self.basis}/{pfad.lstrip('/')}",
            data=urllib.parse.urlencode(daten or {}).encode("utf-8"),
            method="POST", headers=kopf or {},
        )
        class _OhneUmleitung(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *_: object) -> None:
                return None
        oeffner = urllib.request.build_opener(_OhneUmleitung)
        try:
            with oeffner.open(anfrage, timeout=10) as antwort:
                return antwort.status, antwort.headers.get("Location", "")
        except urllib.error.HTTPError as fehler:
            return fehler.code, fehler.headers.get("Location", "")

    def test_aufgabe_erledigen(self) -> None:
        akte = self.ablage.eine("SELECT id FROM aufgabe WHERE titel LIKE 'Akteneinsicht%'")
        code, ziel = self._post(f"aufgabe/{akte['id']}/erledigt")
        self.assertEqual(code, 303)
        self.assertEqual(ziel, "/aufgaben")
        zeile = self.ablage.eine("SELECT status FROM aufgabe WHERE id = ?", akte["id"])
        self.assertEqual(zeile["status"], "erledigt")

    def test_entscheidung_erfassen(self) -> None:
        code, _ = self._post("entscheidung", {
            "thema": "B.1", "entscheidung": "Warnflagge belassen",
            "begruendung": "Sonst faellt das ganze Segment weg.",
            "betroffene_regeln": "B.1"})
        self.assertEqual(code, 303)
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM entscheidung"), 1)

    def test_entscheidung_ohne_thema_wird_abgewiesen(self) -> None:
        self._post("entscheidung", {"thema": "", "entscheidung": "x"})
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM entscheidung"), 0)

    def test_referenzwert_mit_komma(self) -> None:
        """Deutsche Schreibweise muss durchgehen."""
        code, _ = self._post("referenzwert/miete", {
            "ort": "Plauen", "unterer_rand": "4,20", "quelle": "Mietspiegel",
            "ist_belegt": "ja"})
        self.assertEqual(code, 303)
        self.assertEqual(self.ablage.marktuntergrenze("Plauen"), (4.20, True, "ort"))

    def test_merkmal_eintragen_rechnet_neu(self) -> None:
        code, ziel = self._post(f"objekt/{self.objekt_id}/merkmal",
                                {"hausgeld": "178,50", "abgeschlossen": "ja"})
        self.assertEqual(code, 303)
        self.assertEqual(ziel, f"/objekt/{self.objekt_id}")
        zeile = self.ablage.eine("SELECT hausgeld, abgeschlossen FROM objekt WHERE id = ?",
                                 self.objekt_id)
        self.assertEqual(zeile["hausgeld"], 178.50)
        self.assertTrue(zeile["abgeschlossen"])
        # Neu gerechnet wird, aber nicht neu angelegt: je Objekt und Tag
        # bleibt es bei einer Zeile, die fortgeschrieben wird.
        self.assertEqual(self.ablage.wert(
            "SELECT count(*) FROM bewertung WHERE objekt_id = ?", self.objekt_id), 1)
        self.assertIsNotNone(self.ablage.wert(
            "SELECT b_gerechnet FROM bewertung WHERE objekt_id = ?", self.objekt_id))

    def test_umleitung_beachtet_den_ingress_praefix(self) -> None:
        praefix = "/api/hassio_ingress/abc123"
        code, ziel = self._post(f"{praefix}/aufgaben/aktualisieren",
                                kopf={"X-Ingress-Path": praefix})
        self.assertEqual(code, 303)
        self.assertEqual(ziel, f"{praefix}/aufgaben")

    def test_diagnosebericht_ueber_die_oberflaeche(self) -> None:
        import urllib.request
        for pfad in ("diagnose", "diagnose/voll"):
            with self.subTest(pfad=pfad):
                with urllib.request.urlopen(f"{self.basis}/{pfad}", timeout=15) as antwort:
                    self.assertEqual(antwort.status, 200)
                    text = antwort.read().decode("utf-8")
                self.assertIn("# Diagnosebericht", text)
                self.assertIn("Selbstprüfung", text)
        self.assertIn("Objektstichprobe", text)

    def test_vorlage_einspielen_ueber_die_oberflaeche(self) -> None:
        """Schreibt in einen Wegwerfordner, nicht in den echten /config/zvg."""
        import os
        ordner = Path(self.verzeichnis.name) / "konfig"
        alt = os.environ.get("ZVG_KONFIG_DIR")
        os.environ["ZVG_KONFIG_DIR"] = str(ordner)
        try:
            self.server.RequestHandlerClass.dienst.k = konfig.lade("config.toml")
            code, ziel = self._post("vorlage/erneuern/gemeinden.csv")
        finally:
            if alt is None:
                os.environ.pop("ZVG_KONFIG_DIR", None)
            else:
                os.environ["ZVG_KONFIG_DIR"] = alt
        self.assertEqual(code, 303)
        self.assertEqual(ziel, "/laeufe")
        self.assertTrue((ordner / "gemeinden.csv").exists())

    def test_unbekannte_vorlage_wird_abgewiesen(self) -> None:
        code, _ = self._post("vorlage/erneuern/../../etc/passwd")
        self.assertIn(code, (303, 404))

    def test_unbekannter_weg_ist_404(self) -> None:
        self.assertEqual(self._post("gibtsnicht")[0], 404)


if __name__ == "__main__":
    unittest.main()


class TestKaputteAdressen(unittest.TestCase):
    """Acht Adressen antworteten mit HTTP 500 und einem Traceback samt
    Quellcode und Dateipfaden - ein blankes int() ohne Pruefung."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        konfig.vorlagen_anlegen(Path(self.ordner.name))
        self.k = konfig.lade(Path(self.ordner.name) / "config.toml")
        self.ablage = db.Ablage(Path(self.ordner.name) / "z.sqlite3")
        self.addCleanup(self.ablage.schliessen)
        regelstand_id, _ = self.ablage.regelstand_sichern(self.k.regelstand())
        objekt_id, _ = self.ablage.objekt_sichern(
            {"aktenzeichen": "1 K 1/26", "land": "sachsen", "ort": "Plauen",
             "verkehrswert": 35600.0}, {"verkehrswert": "trefferliste"})
        self.ablage.bewertung_sichern(objekt_id, regeln.bewerte(regeln.Objekt(
            aktenzeichen="1 K 1/26", land="sachsen", ort="Plauen",
            verkehrswert=35600.0, einwohner=60000), self.k), regelstand_id)
        self.objekt_id = objekt_id

    def _hole(self, weg: str) -> tuple[int, str]:
        import urllib.error
        import urllib.request
        server = web.starte(self.k, self.ablage, port=0)
        port = server.server_address[1]
        faden = threading.Thread(target=server.serve_forever, daemon=True)
        faden.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{weg}", timeout=20) as a:
                return a.status, a.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as fehler:
            return fehler.code, fehler.read().decode("utf-8", "replace")
        finally:
            server.shutdown()

    def test_unbrauchbare_objektnummer_gibt_404(self) -> None:
        for weg in ("/objekt/abc", "/objekt/1.5", "/objekt/99999999999999999999999",
                    "/objekt/-1", "/objekt/0", "/dossier/abc", "/kontext/abc",
                    "/objekt/1%2F2"):
            with self.subTest(weg=weg):
                code, _ = self._hole(weg)
                self.assertEqual(code, 404)

    def test_post_adresse_per_get_gibt_404(self) -> None:
        for weg in (f"/objekt/{self.objekt_id}/merkmal", f"/dossier/{self.objekt_id}/ablegen"):
            with self.subTest(weg=weg):
                self.assertEqual(self._hole(weg)[0], 404)

    def test_echte_adressen_gehen_weiter(self) -> None:
        for weg in (f"/objekt/{self.objekt_id}", f"/dossier/{self.objekt_id}",
                    f"/kontext/{self.objekt_id}", "/objekt/99"):
            with self.subTest(weg=weg):
                self.assertEqual(self._hole(weg)[0], 200)

    def test_kein_traceback_in_der_antwort(self) -> None:
        """Der Traceback gehoert ins Protokoll, nicht in die Antwort - er
        enthaelt Quellcode und Dateipfade. Hinter dem Ingress ist das ein
        geringes Risiko, bei einem blossen docker run nicht."""
        echt = web.Ansichten.objekt

        def kaputt(self, *a, **kw):          # noqa: ANN001, ARG001
            raise RuntimeError("absichtlich")

        web.Ansichten.objekt = kaputt
        try:
            code, inhalt = self._hole(f"/objekt/{self.objekt_id}")
        finally:
            web.Ansichten.objekt = echt

        self.assertEqual(code, 500)
        self.assertNotIn("Traceback", inhalt)
        self.assertNotIn("web.py", inhalt)
        self.assertNotIn("/home/", inhalt)
        self.assertNotIn("absichtlich", inhalt)
        self.assertIn("Protokoll", inhalt)


class TestBeschaedigteFelder(unittest.TestCase):
    """Die Kaskade ist ein schemafreier JSON-Block. Aendert eine spaetere
    Fassung ihren Aufbau, stirbt sonst jede Seite ueber alten Zeilen."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        konfig.vorlagen_anlegen(Path(self.ordner.name))
        self.k = konfig.lade(Path(self.ordner.name) / "config.toml")
        self.ablage = db.Ablage(Path(self.ordner.name) / "z.sqlite3")
        self.addCleanup(self.ablage.schliessen)
        self.regelstand_id, _ = self.ablage.regelstand_sichern(self.k.regelstand())

    def _objekt(self, nummer: int) -> int:
        objekt_id, _ = self.ablage.objekt_sichern(
            {"aktenzeichen": f"{nummer} K {nummer}/26", "land": "sachsen",
             "ort": "Plauen", "verkehrswert": 35600.0},
            {"verkehrswert": "trefferliste"})
        self.ablage.bewertung_sichern(objekt_id, regeln.bewerte(regeln.Objekt(
            aktenzeichen=f"{nummer} K {nummer}/26", land="sachsen", ort="Plauen",
            verkehrswert=35600.0, einwohner=60000), self.k), self.regelstand_id)
        return objekt_id

    def test_json_feld_faengt_jeden_schaden(self) -> None:
        self.assertEqual(db.json_feld('{kaputt', {}), {})
        self.assertEqual(db.json_feld("null", []), [])
        self.assertEqual(db.json_feld(None, []), [])
        self.assertEqual(db.json_feld("", {}), {})
        # Ein Wert vom falschen Typ ist auch ein Schaden.
        self.assertEqual(db.json_feld('"text"', []), [])
        self.assertEqual(db.json_feld('[1, 2]', []), [1, 2])

    def test_dossier_ueber_einer_unvollstaendigen_kaskade(self) -> None:
        import dossier as dossier_modul

        objekt_id = self._objekt(3)
        with self.ablage.schreiben() as verbindung:
            verbindung.execute(
                """UPDATE bewertung SET kaskade = '[{"regel":"B1"}]' WHERE objekt_id = ?""",
                (objekt_id,))
        text = dossier_modul.erzeuge(self.k, self.ablage, objekt_id)
        self.assertIn("B1", text)
        self.assertIn("K.-o.-Prüfung", text)

    def test_unlesbare_herkunftskarte(self) -> None:
        import dossier as dossier_modul

        objekt_id = self._objekt(2)
        with self.ablage.schreiben() as verbindung:
            verbindung.execute("UPDATE objekt SET quelle_je_feld = '{kaputt' WHERE id = ?",
                               (objekt_id,))
        text = dossier_modul.erzeuge(self.k, self.ablage, objekt_id)
        self.assertIn("Terminsdossier", text)
        self.assertIn("Höchstgebot", text)


# ---------------------------------------------------------------------------
#  Aufbewahrung - die Wiederholung geht, der Verlauf bleibt
# ---------------------------------------------------------------------------


class TestBewertungenAusduennen(unittest.TestCase):
    """Gemessener Anlass: 800 Termine x 365 Tage = 292.000 Zeilen, 1.161 MB.

    Die Kaskade allein traegt 3.190 Byte je Zeile. Die vier Zaehler der
    Startseite brauchten damit zusammen 7,8 s. Ausgeduennt werden darf
    aber nur, was dasselbe noch einmal sagt - der Verlauf ist Beleg und
    kein Ballast.
    """

    def setUp(self) -> None:
        self.verzeichnis = tempfile.TemporaryDirectory()
        self.ablage = db.Ablage(Path(self.verzeichnis.name) / "t.sqlite3")
        with self.ablage.schreiben() as verbindung:
            verbindung.execute(
                "INSERT INTO objekt (aktenzeichen, land, erfasst_am, gesehen_am)"
                " VALUES ('1 K 1/24', 'sachsen', '2024-01-01', '2024-01-01')")
            self.objekt_id = int(verbindung.execute(
                "SELECT max(id) AS i FROM objekt").fetchone()["i"])

    def tearDown(self) -> None:
        self.ablage.schliessen()
        self.verzeichnis.cleanup()

    def _zeile(self, vor_tagen: int, status: str, regelstand: int | None = None) -> None:
        with self.ablage.schreiben() as verbindung:
            verbindung.execute(
                "INSERT INTO bewertung (objekt_id, datum, status, regelstand_id)"
                " VALUES (?,?,?,?)",
                (self.objekt_id,
                 (date.today() - timedelta(days=vor_tagen)).isoformat(),
                 status, regelstand),
            )

    def _verlauf(self) -> list[tuple[str, str]]:
        return [(z["datum"], z["status"]) for z in self.ablage.alle(
            "SELECT datum, status FROM bewertung WHERE objekt_id = ? ORDER BY id",
            self.objekt_id)]

    def _tag(self, vor_tagen: int) -> str:
        return (date.today() - timedelta(days=vor_tagen)).isoformat()

    def test_wiederholung_faellt_weg_uebergaenge_bleiben(self) -> None:
        for tag in range(200, 150, -1):
            self._zeile(tag, "unvollstaendig")
        for tag in range(150, 100, -1):
            self._zeile(tag, "abgelehnt")
        for tag in range(100, 90, -1):
            self._zeile(tag, "treffer")

        entfernt = self.ablage.bewertungen_ausduennen(30)

        # Uebrig: die erste Zeile, die beiden Wechsel und die juengste.
        self.assertEqual(self._verlauf(), [
            (self._tag(200), "unvollstaendig"),
            (self._tag(150), "abgelehnt"),
            (self._tag(100), "treffer"),
            (self._tag(91), "treffer"),
        ])
        self.assertEqual(entfernt, 110 - 4)

    def test_innerhalb_der_frist_bleibt_jeder_tag(self) -> None:
        for tag in range(20, 0, -1):
            self._zeile(tag, "abgelehnt")

        self.assertEqual(self.ablage.bewertungen_ausduennen(30), 0)
        self.assertEqual(len(self._verlauf()), 20)

    def test_ein_regelstandwechsel_ist_ein_uebergang(self) -> None:
        """Gleicher Status, andere Regeln - das ist eine Aussage, keine Wiederholung."""
        with self.ablage.schreiben() as verbindung:
            for stand in (1, 2):
                verbindung.execute(
                    "INSERT INTO regelstand (datei_hash, datum, aenderung, begruendung,"
                    " erfasst_am) VALUES (?,?,?,?,?)",
                    (f"hash{stand}", "2026-01-01", "", "", "2026-01-01"))
        for tag in range(200, 150, -1):
            self._zeile(tag, "abgelehnt", regelstand=1)
        for tag in range(150, 100, -1):
            self._zeile(tag, "abgelehnt", regelstand=2)

        self.ablage.bewertungen_ausduennen(30)

        self.assertEqual(self._verlauf(), [
            (self._tag(200), "abgelehnt"),
            (self._tag(150), "abgelehnt"),
            (self._tag(101), "abgelehnt"),
        ])

    def test_die_juengste_zeile_bleibt_auch_wenn_sie_alt_ist(self) -> None:
        """Ein Objekt, dessen Termin lange vorbei ist, verliert seine Bewertung nicht."""
        for tag in range(400, 395, -1):
            self._zeile(tag, "abgelehnt")

        self.ablage.bewertungen_ausduennen(30)

        self.assertEqual(self._verlauf(),
                         [(self._tag(400), "abgelehnt"), (self._tag(396), "abgelehnt")])

    def test_null_schaltet_das_ausduennen_ab(self) -> None:
        for tag in range(200, 150, -1):
            self._zeile(tag, "abgelehnt")

        self.assertEqual(self.ablage.bewertungen_ausduennen(0), 0)
        self.assertEqual(len(self._verlauf()), 50)

    def test_zweites_objekt_bleibt_unberuehrt(self) -> None:
        """Das Fenster laeuft je Objekt - lag() darf nicht ueber die Grenze sehen."""
        with self.ablage.schreiben() as verbindung:
            verbindung.execute(
                "INSERT INTO objekt (aktenzeichen, land, erfasst_am, gesehen_am)"
                " VALUES ('2 K 2/24', 'sachsen', '2024-01-01', '2024-01-01')")
            zweites = int(verbindung.execute(
                "SELECT max(id) AS i FROM objekt").fetchone()["i"])
            for tag in (200, 199):
                verbindung.execute(
                    "INSERT INTO bewertung (objekt_id, datum, status) VALUES (?,?,?)",
                    (zweites, (date.today() - timedelta(days=tag)).isoformat(), "treffer"))
        for tag in (198, 197):
            self._zeile(tag, "treffer")

        self.ablage.bewertungen_ausduennen(30)

        # Beide Objekte behalten ihre erste Zeile - obwohl der Status
        # ueber die Objektgrenze hinweg derselbe ist.
        for wessen in (self.objekt_id, zweites):
            self.assertEqual(
                self.ablage.wert(
                    "SELECT count(*) FROM bewertung WHERE objekt_id = ?", wessen), 2)

    def test_der_index_auf_die_juengste_bewertung_steht(self) -> None:
        """Ohne ihn liest jede Zaehlung die ganze Tabelle samt JSON-Spalten."""
        self.assertIsNotNone(self.ablage.eine(
            "SELECT 1 FROM sqlite_master WHERE type = 'index'"
            "   AND name = 'ix_bewertung_neueste'"))


class TestStartseitenzaehler(_Grundlage):
    """Die vier Zaehler kommen jetzt aus EINER Abfrage statt aus vier.

    Vier Abfragen rechneten die Untersuchung "juengste Bewertung je Objekt"
    viermal fuer die ganze Tabelle neu; gemessen an 292.000 echten Zeilen
    waren das 1,9 s je Zaehler. Die Zahlen muessen dieselben bleiben.
    """

    #: Die alte Fassung, Wort fuer Wort - als Massstab, nicht als Vorbild.
    ALTE_ABFRAGE = (
        "SELECT count(*) FROM bewertung b WHERE b.status = ?"
        " AND b.id = (SELECT max(id) FROM bewertung WHERE objekt_id = b.objekt_id)"
    )

    def _neue_zaehlung(self) -> dict[str, int]:
        return {
            zeile["status"]: int(zeile["anzahl"])
            for zeile in self.ablage.alle(
                "SELECT b.status AS status, count(*) AS anzahl FROM bewertung b"
                "  JOIN (SELECT max(id) AS id FROM bewertung GROUP BY objekt_id) j"
                "    ON j.id = b.id"
                " GROUP BY b.status")
        }

    def test_gleiche_zahlen_wie_die_alte_fassung(self) -> None:
        # Drei weitere Objekte mit je zwei Bewertungen, damit "juengste je
        # Objekt" ueberhaupt etwas zu tun hat.
        for nummer, (alt, neu) in enumerate(
                (("abgelehnt", "treffer"), ("treffer", "beobachten"),
                 ("beobachten", "unvollstaendig")), start=2):
            objekt_id = self._objekt_anlegen(aktenzeichen=f"24 K 29{nummer}/24")
            with self.ablage.schreiben() as verbindung:
                verbindung.execute("DELETE FROM bewertung WHERE objekt_id = ?", (objekt_id,))
                for tag, status in ((2, alt), (1, neu)):
                    verbindung.execute(
                        "INSERT INTO bewertung (objekt_id, datum, status) VALUES (?,?,?)",
                        (objekt_id,
                         (date.today() - timedelta(days=tag)).isoformat(), status))

        neu_gezaehlt = self._neue_zaehlung()
        for name in ("treffer", "beobachten", "unvollstaendig", "abgelehnt"):
            self.assertEqual(
                neu_gezaehlt.get(name, 0),
                self.ablage.wert(self.ALTE_ABFRAGE, name) or 0,
                f"Zaehler '{name}' weicht von der alten Fassung ab",
            )

    def test_nur_der_juengste_stand_zaehlt(self) -> None:
        """Ein gestern abgelehntes, heute getroffenes Objekt zaehlt einmal - als Treffer."""
        with self.ablage.schreiben() as verbindung:
            verbindung.execute("DELETE FROM bewertung WHERE objekt_id = ?", (self.objekt_id,))
            for tag, status in ((2, "abgelehnt"), (1, "abgelehnt"), (0, "treffer")):
                verbindung.execute(
                    "INSERT INTO bewertung (objekt_id, datum, status) VALUES (?,?,?)",
                    (self.objekt_id,
                     (date.today() - timedelta(days=tag)).isoformat(), status))

        self.assertEqual(self._neue_zaehlung(), {"treffer": 1})

    def test_die_startseite_zeigt_die_zahlen_an(self) -> None:
        server = web.starte(self.k, self.ablage, port=0)
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{server.server_address[1]}/", timeout=10) as antwort:
                seite = antwort.read().decode("utf-8")
        finally:
            server.shutdown()
            server.server_close()
        for name in ("Treffer", "Beobachten", "Handprüfung", "Abgelehnt"):
            self.assertIn(name, seite)
