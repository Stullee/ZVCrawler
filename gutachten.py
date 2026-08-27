"""Phase 2: Der Gutachtenleser.

Das ist der eigentliche Wert. Vier von vier bisherigen Gutachteneinsichten
haben ein Objekt VERSCHLECHTERT. Kein Zufall: In der Zwangsversteigerung
setzt den Verkehrswert jemand, der die Maengel kennt - ein niedriger
Quadratmeterpreis IST der Mangelabzug. Wer nur Trefferlisten filtert,
sortiert nach Mangelhoehe.

Vorgehen, in dieser Reihenfolge:
  1. pdftotext -layout
  2. Suchmuster aus parse.py
  3. Fuer alles, was dann noch fehlt: ein Modellaufruf je PDF, der genau
     diese Felder als JSON liefert - mit der ausdruecklichen Anweisung,
     null zu liefern statt zu raten, und zu jedem Wert die Fundstelle als
     woertliches Zitat.

Ein Feld ohne Zitat wird verworfen. Liegt Text vor, wird das Zitat
zusaetzlich gegen den Text geprueft; wo es nicht auffindbar ist, faellt
das Feld ebenfalls weg. Bei Bild-PDFs ohne Textebene (Greiz) ist diese
Pruefung nicht moeglich - solche Felder werden als ungeprueft gefuehrt
und in der Oberflaeche entsprechend gekennzeichnet.
"""

from __future__ import annotations

import difflib
import logging
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import parse
import regeln
from konfig import Konfig
from llm import LLMFehler, Modell, pdf_block, text_block

log = logging.getLogger("zvg.gutachten")


@dataclass
class Feldwert:
    """Ein aus dem Gutachten gelesener Wert mit seiner Fundstelle."""

    feld: str
    wert: Any
    zitat: str
    seite: int | None = None
    weg: str = "muster"            # muster | modell
    zitat_geprueft: bool = False

    @property
    def traegt(self) -> bool:
        return self.wert is not None and bool(self.zitat)


@dataclass
class Gutachten:
    """Ergebnis einer PDF-Auswertung."""

    pfad: str
    text: str
    seiten: int = 0
    hat_textebene: bool = True
    felder: dict[str, Feldwert] = field(default_factory=dict)
    zustandstexte: dict[str, str] = field(default_factory=dict)
    verworfen: list[str] = field(default_factory=list)
    hinweise: list[str] = field(default_factory=list)
    modell_benutzt: bool = False
    tokens: tuple[int, int] = (0, 0)
    #: Was fuer ein Schriftstueck das ueberhaupt ist. Siehe DOKUMENTARTEN.
    art: str = "unbekannt"

    def wert(self, feld: str) -> Any:
        eintrag = self.felder.get(feld)
        return eintrag.wert if eintrag else None

    def zitat(self, feld: str) -> str | None:
        eintrag = self.felder.get(feld)
        return eintrag.zitat if eintrag else None

    def als_dict(self) -> dict[str, Any]:
        return {name: eintrag.wert for name, eintrag in self.felder.items()}


# ---------------------------------------------------------------------------
#  Feldkatalog: welches Muster, welche Grenzen, welcher Typ
# ---------------------------------------------------------------------------

#: (Feldname, Muster, Grenzenschluessel, Ausschlussmuster)
ZAHLENFELDER: tuple[tuple[str, tuple[re.Pattern[str], ...], str | None, re.Pattern[str] | None], ...] = (
    ("bog_instandsetzung", parse.BOG_MUSTER, "bog", None),
    ("vervielfaeltiger", parse.VERVIELFAELTIGER_MUSTER, "vervielfaeltiger", None),
    ("ist_miete_jahr", parse.JAHRESMIETE_MUSTER, "jahresmiete", parse.AUSSCHLUSS_MIETE),
    ("miete_monat", parse.MONATSMIETE_MUSTER, "monatsmiete", parse.AUSSCHLUSS_MIETE),
    ("hausgeld_monat", parse.HAUSGELD_MUSTER, "hausgeld", None),
    ("flaeche", parse.FLAECHE_MUSTER, "flaeche", None),
)

#: (Feldname, Muster fuer 'ja', Muster fuer 'nein')
JA_NEIN_FELDER: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    ("innenbesichtigung", parse.INNENBESICHTIGUNG_JA, parse.INNENBESICHTIGUNG_NEIN),
    ("denkmal", parse.DENKMAL_JA, parse.DENKMAL_NEIN),
    ("vermietet", parse.VERMIETET_JA, parse.VERMIETET_NEIN),
)

#: Felder, die das Modell liefern soll, wenn die Muster nichts finden.
MODELLFELDER: dict[str, tuple[str, str]] = {
    # Feldname: (JSON-Typ, Erlaeuterung fuer das Modell)
    "bog_instandsetzung": ("number", "Instandsetzungskosten, die der Gutachter als besondere objektspezifische Grundstuecksmerkmale (boG) ausweist, in Euro. NICHT der Verkehrswert, NICHT der Bodenwertanteil."),
    "vervielfaeltiger": ("number", "Rohertragsvervielfaeltiger, also Verkehrswert geteilt durch Jahreskaltmiete. Eine Zahl zwischen 1 und 40, KEIN Eurobetrag."),
    "ist_miete_jahr": ("number", "Jahreskaltmiete in Euro pro JAHR, sofern sie im Klartext genannt ist. Steht nur eine Monatsmiete da, gehoert sie in ist_miete_monat, nicht hierher. Der Rohertragsvervielfaeltiger ist KEINE Miete."),
    "ist_miete_monat": ("number", "Kaltmiete in Euro pro MONAT, sofern im Klartext genannt."),
    "hausgeld_monat": ("number", "Hausgeld oder Wohngeld in Euro pro Monat."),
    "flaeche": ("number", "Wohnflaeche in Quadratmetern."),
    "mea": ("string", "Miteigentumsanteil in der Schreibweise des Gutachtens, etwa '58 / 1.000'."),
    "baujahr": ("integer", "Baujahr des Gebaeudes als vierstellige Jahreszahl."),
    "sanierungsjahr": ("integer", "Jahr der letzten Sanierung oder Komplettmodernisierung."),
    "verkehrswert": ("number", "Vom Gutachter festgesetzter Verkehrswert in Euro."),
    "denkmal": ("boolean", "Steht das Objekt unter Denkmalschutz? true nur bei ausdruecklicher Aussage."),
    "innenbesichtigung": ("boolean", "Hat der Gutachter die Wohnung von INNEN besichtigt? true nur bei ausdruecklicher Aussage."),
    "vermietet": ("boolean", "Ist die Einheit vermietet? false bei Leerstand."),
    "abgeschlossen": ("boolean", "Ist die Wohnung in sich abgeschlossen? false, wenn der Text das Gegenteil sagt."),
    "energieklasse": ("string", "Energieeffizienzklasse als einzelner Buchstabe A bis H."),
    "instandhaltungsstau": ("boolean", "Nennt das Gutachten einen Instandhaltungsstau, Instandsetzungsrueckstau oder erheblichen Instandsetzungsbedarf?"),
    "aktenzeichen": ("string", "Gerichtliches Aktenzeichen, etwa '3 K 25/24'."),
    "ort": ("string", "Ort, in dem das Objekt liegt."),
    "objektart": ("string", "Objektart in der Schreibweise des Gutachtens."),
    "zustandstext": ("string", "Woertliche Zusammenstellung der Aussagen zu Zustand, Schaeden und Maengeln. NUR woertliche Zitate aus dem Gutachten, aneinandergereiht, nichts Eigenes."),
}

SYSTEM_EXTRAKTION = """Du liest Verkehrswertgutachten und Exposes aus deutschen \
Zwangsversteigerungsverfahren und gibst einzelne Felder zurueck.

Diese Regeln sind bindend:

1. RATE NIE. Steht ein Wert nicht im Dokument, liefere null. Leite nichts ab,
   interpoliere nichts, uebertrage nichts von einem aehnlichen Objekt. Ein
   fehlender Wert ist ein richtiges Ergebnis; ein erfundener Wert ist ein
   Schaden.
2. ZU JEDEM WERT EIN ZITAT. Gib zu jedem Feld, das du fuellst, unter "zitat"
   die Fundstelle als WOERTLICHES, unveraendertes Zitat aus dem Dokument an -
   Zeichen fuer Zeichen so, wie es dort steht. Fasse nicht zusammen,
   uebersetze nicht, korrigiere keine Tippfehler. Ein Feld ohne woertliches
   Zitat wird verworfen.
3. RECHNE NICHT UM. Trage Werte in der Einheit ein, in der sie dastehen.
   Eine Jahresmiete gehoert in das Jahresfeld, eine Monatsmiete in das
   Monatsfeld. Rechne eine Monatsmiete NICHT in eine Jahresmiete um.
4. VERWECHSLE NICHT MIETE UND VERVIELFAELTIGER. Der
   Rohertragsvervielfaeltiger ist der Quotient Verkehrswert / Jahreskaltmiete
   und liegt typischerweise zwischen 1 und 40. Er ist KEINE Miete, auch wenn
   in der Tabelle ein Eurozeichen dahintersteht.
5. NUR AUSDRUECKLICHES. Setze einen Wahrheitswert nur, wenn das Dokument die
   Aussage ausdruecklich trifft. Schweigen ist null, nicht false.

Gib ausschliesslich das vereinbarte JSON zurueck."""


def _schema(felder: list[str]) -> dict[str, Any]:
    """Baut den JSON-Bauplan: je Feld ein Wert, ein Zitat und eine Seite."""
    eigenschaften: dict[str, Any] = {}
    for name in felder:
        typ, erlaeuterung = MODELLFELDER[name]
        eigenschaften[name] = {
            "type": "object",
            "description": erlaeuterung,
            "properties": {
                "wert": {"type": [typ, "null"], "description": erlaeuterung},
                "zitat": {
                    "type": ["string", "null"],
                    "description": "Woertliches, unveraendertes Zitat aus dem Dokument. "
                                   "null, wenn der Wert null ist.",
                },
                "seite": {"type": ["integer", "null"], "description": "Seitenzahl der Fundstelle."},
            },
            "required": ["wert", "zitat", "seite"],
            "additionalProperties": False,
        }
    return {
        "type": "object",
        "properties": eigenschaften,
        "required": list(eigenschaften),
        "additionalProperties": False,
    }


# ---------------------------------------------------------------------------
#  PDF zu Text
# ---------------------------------------------------------------------------


def pdf_text(pfad: str | Path, k: Konfig) -> tuple[str, int]:
    """pdftotext -layout. Gibt (Text, Seitenzahl) zurueck.

    Fehlt pdftotext, ist das kein Absturz, sondern ein leerer Text - dann
    uebernimmt das Modell. Im Dockerfile steht poppler-utils, damit das
    nicht der Regelfall wird.
    """
    werkzeug = str(k("gutachten.pdftotext", "pdftotext"))
    optionen = [str(o) for o in k("gutachten.pdftotext_optionen", ["-layout"])]
    try:
        fertig = subprocess.run(
            [werkzeug, *optionen, str(pfad), "-"],
            capture_output=True, text=True, timeout=120,
        )
        text = fertig.stdout or ""
    except (FileNotFoundError, subprocess.SubprocessError) as fehler:
        log.warning("pdftotext nicht verfuegbar (%s) - es bleibt der Modellweg", fehler)
        text = ""
    seiten = text.count("\f") + 1 if text else 0
    return text, seiten


def _zitat_gefunden(zitat: str, text: str, mindestaehnlichkeit: float) -> bool:
    """Steht das Zitat so im Text?

    Erst woertlich, dann nachsichtig ueber die Aehnlichkeit - pdftotext
    zerreisst Tabellen und setzt Leerraum anders, als das Modell ihn sieht.
    """
    if not zitat or not text:
        return False
    n_zitat, n_text = parse.normiere(zitat), parse.normiere(text)
    if not n_zitat:
        return False
    if n_zitat in n_text:
        return True
    # Nachsichtiger Vergleich gegen das aehnlichste Textfenster.
    fenster = max(len(n_zitat), 20)
    beste = 0.0
    schritt = max(1, fenster // 4)
    vergleicher = difflib.SequenceMatcher(a=n_zitat, autojunk=False)
    for start in range(0, max(1, len(n_text) - fenster + 1), schritt):
        vergleicher.set_seq2(n_text[start:start + fenster])
        beste = max(beste, vergleicher.quick_ratio())
        if beste >= mindestaehnlichkeit and vergleicher.ratio() >= mindestaehnlichkeit:
            return True
    return False


# ---------------------------------------------------------------------------
#  Auswertung
# ---------------------------------------------------------------------------


# ===========================================================================
#  Was fuer ein Schriftstueck ist das ueberhaupt?
# ===========================================================================
#
# Die frei angehaengten Dateien einer Trefferliste sind in aller Regel die
# Terminsbestimmung des Gerichts, nicht das Verkehrswertgutachten. Das ist
# kein Fehler der Anwendung, sondern die Lage: das Gutachten liegt meist nur
# beim Amtsgericht aus. Es muss aber DASTEHEN - sonst liest sich
# "15 Gutachten ausgewertet, 16 Felder" wie ein Versagen des Lesers, obwohl
# in den Dateien schlicht nichts von dem steht, was gesucht wird.
#
# Reihenfolge zaehlt: das erste zutreffende Kennzeichen gewinnt.
DOKUMENTARTEN: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("verkehrswertgutachten", (
        r"Verkehrswertgutachten",
        r"Gutachten\s+(?:ü|ue)ber\s+den\s+Verkehrswert",
        r"Wertermittlungsstichtag",
        r"Ertragswertverfahren",
        r"Sachwertverfahren",
        r"(?:§|Paragraph)\s*194\s+BauGB",
    )),
    ("terminsbestimmung", (
        r"Terminsbestimmung",
        r"Im\s+Wege\s+der\s+Zwangsvollstreckung\s+soll",
        r"Versteigerungstermin\s+bestimmt",
        r"Zwangsversteigerungstermin",
        r"Aufforderung\s+zur\s+Anmeldung",
    )),
    ("expose", (
        r"Expos(?:é|e|ee)\b",
        r"Objektbeschreibung",
    )),
)


def dokumentart(text: str) -> str:
    """Ordnet ein PDF ein. Kein Kennzeichen gefunden -> 'unbekannt'.

    Geraten wird nicht: 'unbekannt' ist eine gueltige Antwort und heisst
    genau das - die Datei traegt keines der bekannten Kennzeichen.
    """
    if not text or len(text.strip()) < 40:
        return "unbekannt"
    anfang = text[:20000]
    for art, kennzeichen in DOKUMENTARTEN:
        for muster in kennzeichen:
            if re.search(muster, anfang, re.IGNORECASE):
                return art
    return "unbekannt"


def lies(
    pfad: str | Path,
    k: Konfig,
    modell: Modell | None = None,
    *,
    nur_muster: bool = False,
) -> Gutachten:
    """Wertet ein Gutachten oder Expose aus."""
    pfad = Path(pfad)
    text, seiten = pdf_text(pfad, k)
    hat_text = len(text.strip()) >= 200

    ergebnis = Gutachten(pfad=str(pfad), text=text, seiten=seiten, hat_textebene=hat_text,
                         art=dokumentart(text))
    if ergebnis.art == "terminsbestimmung":
        ergebnis.hinweise.append(
            "Das ist die Terminsbestimmung des Gerichts, kein Verkehrswertgutachten. "
            "Hausgeld, Ist-Miete und Instandsetzungskosten stehen dort nicht - "
            "dafuer bleibt die Akteneinsicht beim Amtsgericht."
        )
    if not hat_text:
        ergebnis.hinweise.append(
            "Das PDF hat keine Textebene - reines Bild. Die Suchmuster koennen nicht "
            "greifen; die Felder stammen allein aus dem Modell und ihre Zitate lassen "
            "sich nicht gegen einen Text pruefen."
        )

    if hat_text:
        _mit_mustern(ergebnis, k)

    fehlend = [name for name in MODELLFELDER if name not in ergebnis.felder]
    if fehlend and not nur_muster and modell is not None and modell.verfuegbar:
        try:
            _mit_modell(ergebnis, k, modell, fehlend)
        except LLMFehler as fehler:
            ergebnis.hinweise.append(f"Modellaufruf gescheitert: {fehler}")
            log.warning("Modellaufruf fuer %s gescheitert: %s", pfad.name, fehler)
    elif fehlend and modell is not None and not modell.verfuegbar:
        ergebnis.hinweise.append(
            f"Kein Modellaufruf moeglich: {modell.grund_der_nichtverfuegbarkeit()} "
            f"Offen bleiben: {', '.join(sorted(fehlend))}."
        )

    if hat_text:
        ergebnis.zustandstexte = _zustandstexte(text)
    return ergebnis


def lies_text(text: str, k: Konfig, *, herkunft: str = "zitat") -> Gutachten:
    """Laesst die Suchmuster ueber einen Textabschnitt laufen.

    Fuer den Abschnitt "Quellen Beschreibung" der Detailseite: laut
    Kanalwissen ein WOERTLICHES Gutachtenzitat und damit auswertbar - im
    Gegensatz zum KI-Analyse-Block daneben, der teilweise Attrappe ist
    (Falle 1). Bisher wurde dieser Text nur angezeigt und auf
    Abgeschlossenheit geprueft; die Zahlen darin blieben liegen.

    Kein Modellaufruf: fuer ein paar Zeilen Text lohnt er nicht, und die
    Zitatpruefung gegen denselben Text waere zirkulaer.
    """
    ergebnis = Gutachten(pfad=herkunft, text=text or "", seiten=0,
                         hat_textebene=bool((text or "").strip()),
                         art="zitat")
    if ergebnis.hat_textebene:
        _mit_mustern(ergebnis, k)
        ergebnis.zustandstexte = _zustandstexte(ergebnis.text)
    return ergebnis


def _grenzen(k: Konfig, schluessel: str | None) -> tuple[float, float] | None:
    if not schluessel:
        return None
    werte = k(f"gutachten.grenzen.{schluessel}", None)
    if not werte:
        return None
    return float(werte[0]), float(werte[1])


def _mit_mustern(ergebnis: Gutachten, k: Konfig) -> None:
    """Erste Ebene: die Suchmuster aus parse.py."""
    text = ergebnis.text

    for name, muster, grenzschluessel, ausschluss in ZAHLENFELDER:
        wert, zitat = parse.erster_treffer(
            muster, text, ausschluss=ausschluss, grenzen=_grenzen(k, grenzschluessel)
        )
        if wert is not None and zitat:
            ergebnis.felder[name] = Feldwert(
                feld=name, wert=wert, zitat=zitat, weg="muster", zitat_geprueft=True
            )

    for name, ja, nein in JA_NEIN_FELDER:
        treffer_ja, treffer_nein = ja.search(text), nein.search(text)
        if treffer_ja and treffer_nein:
            # Widersprueche werden NICHT aufgeloest, sondern gemeldet.
            ergebnis.hinweise.append(
                f"{name}: Das Dokument enthaelt Aussagen in beide Richtungen "
                f"({' '.join(treffer_ja.group(0).split())!r} gegen "
                f"{' '.join(treffer_nein.group(0).split())!r}). Feld bleibt offen."
            )
            continue
        treffer = treffer_ja or treffer_nein
        if treffer:
            ergebnis.felder[name] = Feldwert(
                feld=name, wert=bool(treffer_ja), zitat=" ".join(treffer.group(0).split()),
                weg="muster", zitat_geprueft=True,
            )

    if "vermietet" in ergebnis.felder:
        vermietet = ergebnis.felder["vermietet"]
        ergebnis.felder["leerstand"] = Feldwert(
            feld="leerstand", wert=not vermietet.wert, zitat=vermietet.zitat,
            weg="muster", zitat_geprueft=True,
        )

    jahr, zitat = parse.baujahr(text)
    if jahr is not None:
        ergebnis.felder["baujahr"] = Feldwert("baujahr", jahr, zitat or "", weg="muster", zitat_geprueft=True)

    treffer = parse.SANIERUNGSJAHR_MUSTER.search(text)
    if treffer:
        ergebnis.felder["sanierungsjahr"] = Feldwert(
            "sanierungsjahr", int(treffer.group("jahr")),
            " ".join(treffer.group(0).split()), weg="muster", zitat_geprueft=True,
        )

    for muster in parse.MEA_MUSTER:
        treffer = muster.search(text)
        if treffer:
            ergebnis.felder["mea"] = Feldwert(
                "mea", f"{treffer.group('zaehler')} / {treffer.group('nenner')}",
                " ".join(treffer.group(0).split()), weg="muster", zitat_geprueft=True,
            )
            break

    treffer = parse.ENERGIEKLASSE_MUSTER.search(text)
    if treffer:
        ergebnis.felder["energieklasse"] = Feldwert(
            "energieklasse", treffer.group("klasse").upper(),
            " ".join(treffer.group(0).split()), weg="muster", zitat_geprueft=True,
        )

    if regeln.text_nicht_abgeschlossen(k, text):
        stelle = parse.zitat_um(text, re.compile("nicht in sich abgeschlossen", re.IGNORECASE)) or ""
        ergebnis.felder["abgeschlossen"] = Feldwert(
            "abgeschlossen", False, stelle, weg="muster", zitat_geprueft=True
        )


def _mit_modell(ergebnis: Gutachten, k: Konfig, modell: Modell, fehlend: list[str]) -> None:
    """Zweite Ebene: ein Modellaufruf fuer genau die offenen Felder."""
    inhalt: list[dict[str, Any]] = []

    # Bei Bild-PDFs geht nur das PDF selbst; sonst reicht der Text und ist
    # erheblich guenstiger.
    if not ergebnis.hat_textebene:
        inhalt.append(pdf_block(ergebnis.pfad))
        inhalt.append(text_block(
            "Das beigefuegte PDF hat keine Textebene. Lies es als Bild.\n\n"
            "Fuelle ausschliesslich die Felder des vereinbarten JSON. "
            "Was nicht dasteht, ist null."
        ))
    else:
        grenze = int(k("gutachten.max_seiten_llm", 80)) * 3000
        auszug = ergebnis.text[:grenze]
        gekuerzt = len(ergebnis.text) > grenze
        if gekuerzt:
            ergebnis.hinweise.append(
                f"Fuer den Modellaufruf wurden die ersten {grenze} Zeichen verwendet "
                f"(von {len(ergebnis.text)}). gutachten.max_seiten_llm erhoehen, wenn "
                "Felder am Dokumentende fehlen."
            )
        inhalt.append(text_block(
            "Hier der mit pdftotext -layout gewonnene Text eines Gutachtens.\n"
            "Fuelle ausschliesslich die Felder des vereinbarten JSON. "
            "Was nicht dasteht, ist null.\n\n"
            "----- BEGINN DOKUMENT -----\n" + auszug + "\n----- ENDE DOKUMENT -----"
        ))

    antwort = modell.frage_struktur(
        system=SYSTEM_EXTRAKTION, inhalt=inhalt, schema=_schema(fehlend)
    )
    ergebnis.modell_benutzt = True
    ergebnis.tokens = (antwort.eingabe_tokens, antwort.ausgabe_tokens)
    ergebnis.hinweise.extend(antwort.hinweise)

    if not antwort.daten:
        ergebnis.hinweise.append("Das Modell hat keine verwertbare Antwort geliefert.")
        return

    zitatpflicht = bool(k("gutachten.zitat_pflicht", True))
    schwelle = float(k("gutachten.zitat_mindestaehnlichkeit", 0.90))

    for name, roh in antwort.daten.items():
        if not isinstance(roh, dict):
            continue
        wert, zitat = roh.get("wert"), (roh.get("zitat") or "").strip()
        if wert is None:
            continue                                   # null ist ein Ergebnis
        if zitatpflicht and not zitat:
            ergebnis.verworfen.append(f"{name}: Wert ohne Zitat geliefert")
            continue

        geprueft = False
        if ergebnis.hat_textebene:
            geprueft = _zitat_gefunden(zitat, ergebnis.text, schwelle)
            if zitatpflicht and not geprueft:
                ergebnis.verworfen.append(
                    f"{name}: Zitat im Dokumenttext nicht auffindbar ({zitat[:70]!r})"
                )
                continue

        wert = _pruefe_grenzen(name, wert, k)
        if wert is None:
            ergebnis.verworfen.append(f"{name}: Wert ausserhalb der Plausibilitaetsgrenzen")
            continue

        ergebnis.felder[name] = Feldwert(
            feld=name, wert=wert, zitat=zitat, seite=roh.get("seite"),
            weg="modell", zitat_geprueft=geprueft,
        )

    if "vermietet" in ergebnis.felder and "leerstand" not in ergebnis.felder:
        vermietet = ergebnis.felder["vermietet"]
        ergebnis.felder["leerstand"] = Feldwert(
            "leerstand", not vermietet.wert, vermietet.zitat,
            weg=vermietet.weg, zitat_geprueft=vermietet.zitat_geprueft,
        )


#: Feldname -> Grenzenschluessel in [gutachten.grenzen]
GRENZSCHLUESSEL = {
    "flaeche": "flaeche",
    "ist_miete_jahr": "jahresmiete",
    "ist_miete_monat": "monatsmiete",
    "hausgeld_monat": "hausgeld",
    "vervielfaeltiger": "vervielfaeltiger",
    "bog_instandsetzung": "bog",
    "verkehrswert": "verkehrswert",
    "baujahr": "baujahr",
    "sanierungsjahr": "baujahr",
}


def _pruefe_grenzen(name: str, wert: Any, k: Konfig) -> Any:
    """Verwirft Zahlen ausserhalb der Grenzen aus config.toml.

    Ein falscher Wert ist schlimmer als gar keiner.
    """
    schluessel = GRENZSCHLUESSEL.get(name)
    if schluessel is None or not isinstance(wert, (int, float)) or isinstance(wert, bool):
        return wert
    grenzen = _grenzen(k, schluessel)
    if grenzen is None:
        return wert
    return wert if grenzen[0] <= float(wert) <= grenzen[1] else None


def _zustandstexte(text: str) -> dict[str, str]:
    """Zieht die Zustands- und Mangelabschnitte woertlich heraus.

    Grundlage fuer B.8, den Sanierungsaufschlag und die Warnhinweise. Der
    Text wird woertlich uebernommen und nie zusammengefasst.
    """
    gefunden: dict[str, str] = {}
    for ueberschrift in parse.ZUSTANDS_UEBERSCHRIFTEN:
        muster = re.compile(
            re.escape(ueberschrift) + r"\s*:?\s*(?P<inhalt>[\s\S]{0,1800})",
            re.IGNORECASE,
        )
        treffer = muster.search(text)
        if treffer:
            inhalt = " ".join(treffer.group("inhalt").split())
            if inhalt:
                gefunden[ueberschrift] = inhalt
    return gefunden
