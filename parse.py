"""Parser fuer Trefferlisten, Detailseiten und Gutachtentexte.

Zwei Ebenen, in dieser Reihenfolge:

  1. JSON.  zvgscout.com laeuft auf Next.js. Der Bestand steckt in
     __NEXT_DATA__ oder in den self.__next_f.push(...)-Bruchstuecken des
     App-Routers. JSON zu lesen ist stabiler, als HTML zu zerlegen.
  2. HTML.  Rueckfallebene, wenn kein JSON auffindbar ist.

Ausserdem: die Suchmuster fuer den Gutachtenleser (BOG_MUSTER,
VERVIELFAELTIGER_MUSTER und Verwandte) - Phase 2 setzt hier auf.

Kein Fremdpaket. Die Anwendung soll in fuenf Jahren noch starten.
"""

from __future__ import annotations

import json
import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import quote
from typing import Any, Iterator

# ===========================================================================
#  Falle 2: Aktenzeichen und Preis kleben im Linktext zusammen
# ===========================================================================
#
#   "0003 K 0025-202417.000 €"  ->  "0003 K 0025-2024" + 17000.0
#
# Naiv den ersten Zahlenblock zu nehmen geht schief: bei
# "0010 K 0019-20221.300.000 €" sind sowohl "1.300.000" als auch
# "21.300.000" syntaktisch gueltige Preise. Nur eine Trennstelle erfuellt
# BEIDE Bedingungen - das Aktenzeichen endet auf eine vierstellige
# Jahreszahl, UND der Rest ist ein vollstaendig gueltiger Preis.

# Ein vollstaendiger deutscher Geldbetrag. ZWEI Schreibweisen, beide belegt:
#   mit Tausenderpunkt   1.300.000   17.000,50
#   ohne Tausenderpunkt  8500        950000      22000,00
#
# Die zweite fehlte. Folge, gemessen: "0003 K 0025-2024 8500 EUR" wurde zu
# Aktenzeichen "0003 K 0025-2024 8" und Verkehrswert 500,00 EUR - eine
# falsche Zahl UND ein falscher Primaerschluessel, und 500 liegt innerhalb
# der Plausibilitaetsgrenzen. Dasselbe Muster steckt ueber _BETRAG in allen
# Betragsmustern: "Instandsetzungskosten: 22000 EUR" kam nie an.
#
# Die Reihenfolge im Wechsel zaehlt: die gepunktete Schreibweise wird zuerst
# versucht, sonst risse \d+ bei "1.300.000" schon nach der ersten Eins ab.
PREIS_TEIL = r"(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d{1,2})?"

#: Kein Ansatz mitten in einer Ziffernfolge. Ohne diesen Blick zurueck
#: griffe der Rueckfall in "-20248500 EUR" die Ziffern ab dem Jahr.
_KEINE_ZIFFER_DAVOR = r"(?<![\d.,])"

# Zwei Lesarten, in dieser Reihenfolge geprueft. Beide verlangen, dass der
# Rest ein VOLLSTAENDIG gueltiger Preis ist (Anker am Zeilenende) - genau das
# macht die Trennstelle eindeutig:
#
#   "0003 K 0025-202417.000 €"  vierstellig: 2024 | 17.000      -> gueltig
#                               zweistellig: 20   | 2417.000    -> ungueltig
#                                            (erste Gruppe haette 4 Stellen)
#   "24 K 291/2444.000 €"       vierstellig: 2444 ist kein Jahr -> faellt aus
#                               zweistellig: 24   | 44.000      -> gueltig
MUSTER_AZ_PREIS_LISTE: tuple[re.Pattern[str], ...] = (
    # Vierstellige Jahreszahl, Trenner darf auch ein Leerzeichen sein.
    re.compile(
        r"^\s*(?P<az>.*?[-/\s]\s*(?P<jahr>(?:19|20)\d{2}))"
        r"(?P<preis>" + PREIS_TEIL + r")"
        # Das Waehrungszeichen ist PFLICHT. Ohne es gibt es keinen Preis, den
        # man abtrennen duerfte - "0003 K 0025-2024" ist nur ein Aktenzeichen.
        r"\s*(?:€|EUR|Euro)\s*$",
        re.IGNORECASE,
    ),
    # Zweistellige Jahreszahl - nur mit ausdruecklichem Trenner "-" oder "/",
    # sonst wird die Lesart zu weit (ein blosses Leerzeichen vor zwei Ziffern
    # kommt in Aktenzeichen zu haeufig vor).
    re.compile(
        r"^\s*(?P<az>.*?[-/]\s*(?P<jahr>\d{2}))"
        r"(?P<preis>" + PREIS_TEIL + r")"
        # Das Waehrungszeichen ist PFLICHT. Ohne es gibt es keinen Preis, den
        # man abtrennen duerfte - "0003 K 0025-2024" ist nur ein Aktenzeichen.
        r"\s*(?:€|EUR|Euro)\s*$",
        re.IGNORECASE,
    ),
)

MUSTER_PREIS = re.compile(
    _KEINE_ZIFFER_DAVOR + r"(?P<preis>" + PREIS_TEIL + r")\s*(?:€|EUR|Euro)",
    re.IGNORECASE,
)

# Aktenzeichen ohne angeklebten Preis. Belegte Formen aus den vier Exposes:
#   "0003 K 0025-2024" | "24 K 291/24" | "3 K 25 / 24" | "K 2/25" | "K 34/25"
# Die fuehrende Abteilungsnummer fehlt bei manchen Gerichten ganz.
# Dieses Muster ist nur ein Tuersteher: es entscheidet, ob ein Linktext
# ueberhaupt wie ein Aktenzeichen aussieht. Die Trennung von Aktenzeichen und
# angeklebtem Preis macht zerlege_preis. Deshalb darf hier hinter der
# Jahreszahl noch etwas stehen - genau das ist bei
# "0003 K 0025-202417.000 €" der Fall.
MUSTER_AZ = re.compile(
    r"(?:(?<=\s)|^)(?P<az>(?:\d{1,4}\s*)?[A-Z]{1,3}\s*\d{1,4}\s*[-/]\s*\d{2,})"
)


def zu_zahl(text: str | None) -> float | None:
    """Deutscher Geldbetrag als float. Nicht deutbar -> None (Grundsatz 2)."""
    if text is None:
        return None
    roh = str(text).strip()
    roh = re.sub(r"(?:€|EUR|Euro)", "", roh, flags=re.IGNORECASE).strip()
    roh = roh.replace(" ", " ").replace(" ", "")
    if not roh:
        return None
    # Deutsches Format: Punkt trennt Tausender, Komma trennt Dezimalen.
    if "," in roh:
        roh = roh.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", roh):
        roh = roh.replace(".", "")
    try:
        return float(roh)
    except ValueError:
        return None


def zerlege_preis(text: str) -> tuple[str, float | None]:
    """Trennt "0003 K 0025-202417.000 €" in Aktenzeichen und Preis.

    Gibt (Aktenzeichen, Preis) zurueck. Laesst sich der Preis nicht
    zweifelsfrei abtrennen, ist er None - geraten wird nicht.
    """
    if text is None:
        return "", None
    roh = " ".join(str(text).replace(" ", " ").split())
    if not roh:
        return "", None

    for muster in MUSTER_AZ_PREIS_LISTE:
        treffer = muster.match(roh)
        if treffer:
            return treffer.group("az").strip(), zu_zahl(treffer.group("preis"))

    # Kein angeklebter Preis: Vielleicht steht der Preis freistehend dahinter.
    preis_treffer = MUSTER_PREIS.search(roh)
    if preis_treffer:
        az = roh[: preis_treffer.start()].strip(" -–—\t")
        return az, zu_zahl(preis_treffer.group("preis"))

    return roh, None


# ===========================================================================
#  Suchmuster fuer den Gutachtenleser (Phase 2)
# ===========================================================================
#
# Die Beschriftung steht oft OHNE Wert auf ihrer Zeile, der Betrag folgt
# erst in der naechsten - so in Plauen:
#
#     [9]  enthaltene objektspez. Grundstuecksmerkmale (boG)
#                          Instandsetzungskosten      22.000,00 EUR
#
# und in Hameln mit anderem Wortlaut ueber zwei Zeilen:
#
#     ./. Wertminderung wegen der besonderen
#         objektspezifischen Grundstuecksmerkmale:        50.000 EUR
#
# Deshalb duerfen die Muster Zeilenumbrueche ueberspringen (DOTALL plus
# begrenzter Zwischenraum), aber nicht beliebig weit - sonst greifen sie
# ueber die halbe Seite.

_ZWISCHEN = r"[\s\S]{0,200}?"          # hoechstens rund zwei Zeilen ueberspringen
_BETRAG = _KEINE_ZIFFER_DAVOR + r"(?P<betrag>" + PREIS_TEIL + r")\s*(?:€|EUR)"

#: Instandsetzungskosten als besondere objektspezifische Grundstuecksmerkmale.
#: Ersetzt nach B.10 den geschaetzten Sanierungspuffer.
BOG_MUSTER: tuple[re.Pattern[str], ...] = (
    # Plauen: Beschriftung, dann in der Folgezeile "Instandsetzungskosten  22.000,00 €"
    re.compile(
        r"objektspez(?:ifische[nr]?)?\.?\s*Grundst(?:ü|ue)cksmerkmale"
        r"[^\n]*\n?" + _ZWISCHEN + r"Instandsetzungskosten\s*" + _BETRAG,
        re.IGNORECASE,
    ),
    # Hameln: "Wertminderung wegen der besonderen objektspezifischen
    #          Grundstücksmerkmale:      50.000 €"
    re.compile(
        r"Wertminderung\s+wegen\s+der\s+besonderen" + _ZWISCHEN
        + r"objektspezifischen\s+Grundst(?:ü|ue)cksmerkmale\s*:?\s*" + _BETRAG,
        re.IGNORECASE,
    ),
    # Allgemein: "(boG)" gefolgt vom Betrag
    re.compile(r"\(\s*boG\s*\)\s*:?" + _ZWISCHEN + _BETRAG, re.IGNORECASE),
    # Allgemein: "Instandsetzungskosten" mit unmittelbar folgendem Betrag
    re.compile(r"Instandsetzungskosten\s*:?\s*" + _BETRAG, re.IGNORECASE),
    re.compile(r"Instandhaltungsr(?:ü|ue)ckstau\s*:?\s*" + _BETRAG, re.IGNORECASE),
)

#: Rohertragsvervielfaeltiger = Verkehrswert / Jahreskaltmiete.
#: Plauen: "[11] Rohertragsvervielfältiger (Verkehrswert / Jahreskaltmiete) 4,54 €"
VERVIELFAELTIGER_MUSTER: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"Rohertragsvervielf(?:ä|ae)ltiger[^\n\d]*(?P<betrag>\d{1,3}(?:,\d{1,2})?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"Vervielf(?:ä|ae)ltiger[^\n\d]*(?P<betrag>\d{1,3}(?:,\d{1,2})?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"Verkehrswert\s*/\s*Jahreskaltmiete[^\n\d]*(?P<betrag>\d{1,3}(?:,\d{1,2})?)",
        re.IGNORECASE,
    ),
)

#: Ist-Miete im Klartext. Chemnitz ist die Falle: dort steht die JAHRESmiete
#: direkt und KEIN Vervielfaeltiger. Wer beides verwechselt, rechnet um den
#: Faktor drei falsch - deshalb sind Jahres- und Monatsmiete streng getrennt.
#: Zeilen, in denen "Jahreskaltmiete" NUR als Nenner eines Faktors vorkommt.
#: Plauen: "[11] Rohertragsvervielfältiger (Verkehrswert / Jahreskaltmiete) 4,54"
#: Wer diesen 4,54 als Miete liest, rechnet um das Dreissigfache falsch.
# Der Zwischenraum zwischen Beschriftung und Betrag. Zwei Anforderungen,
# die sich widersprechen, und beide sind belegt:
#
#   Ziffern MUESSEN erlaubt sein - sonst faellt "Hausgeld (Stand 2024)
#   145,50 EUR" durch, und in -layout-Tabellen steht regelmaessig eine
#   Positionsnummer dazwischen.
#
#   Satzgrenzen duerfen NICHT uebersprungen werden - sonst wird aus
#   "Das Hausgeld ist nicht bekannt. Ruecklage 300,00 EUR" ein Hausgeld
#   von 300 EUR, und das geht in die Gesamtinvestition ein.
#
# Also: jedes Zeichen ausser Semikolon und Zeilenumbruch, und ein Punkt nur
# dann, wenn ihm kein Satzanfang folgt. "ca." und "mtl." bleiben damit
# erlaubt, "bekannt. Ruecklage" nicht.
_ZWISCHENRAUM = r"(?:[^\n;.]|\.(?!\s+[A-ZÄÖÜ]))"

#: 60 statt 40 Zeichen: in Tabellen aus pdftotext -layout steht die
#: Beschriftung links und der Betrag rechts, dazwischen viel Leerraum.
_ABSTAND = _ZWISCHENRAUM + r"{0,60}"

#: Mieten, die keine Kaltmiete sind. Eine Warmmiete enthaelt die
#: Nebenkosten; sie als Kaltmiete zu rechnen hebt die Rendite scheinbar an.
_KEINE_KALTMIETE = r"(?<![a-zäöüß])"
AUSSCHLUSS_MIETE = re.compile(
    r"(?:vervielf(?:ä|ae)ltiger|Verkehrswert\s*/|/\s*Jahres(?:kalt)?miete"
    r"|Rohertrag\s*/|faktor"
    # Eine Warmmiete enthaelt die Nebenkosten, eine Vergleichsmiete gehoert
    # einem anderen Objekt, eine Sollmiete wird nicht gezahlt.
    r"|Warmmiete|Bruttomiete|Inklusivmiete|Vergleichsmiete|Sollmiete"
    r"|einschl(?:ie(?:ß|ss)lich)?\.?\s+Nebenkosten)",
    re.IGNORECASE,
)

JAHRESMIETE_MUSTER: tuple[re.Pattern[str], ...] = (
    re.compile(
        _KEINE_KALTMIETE
        + r"(?:aktuelle\s+)?(?:netto\s*)?Jahres(?:netto)?(?:kalt)?miete" + _ABSTAND
        + _BETRAG + r"\s*(?:p\.?\s*a\.?|/\s*a|j(?:ä|ae)hrlich)?",
        re.IGNORECASE,
    ),
    # "p. a." allein sagt nur, dass es ein Jahreswert ist - NICHT, dass es
    # eine Miete ist. Gemessen als Fehltreffer, alle innerhalb der Grenzen:
    #   "Verwaltervorguetung 1.200,00 EUR p.a."      -> 1200 als Ist-Miete
    #   "Bewirtschaftungskosten 2.480,00 EUR p. a."  -> 2480 als Ist-Miete
    #   "Instandhaltungskosten ... 623,88 EUR p.a."  ->  623 als Ist-Miete
    # Ein Kostenposten als Miete gelesen ist die teuerste Verwechslung im
    # System: die Zahl geht unmittelbar in Rendite und Gebotsstaffel.
    re.compile(
        _KEINE_KALTMIETE + r"(?:Miete|Mietertrag|Mieteinnahmen?|Rohertrag)"
        + _ABSTAND + _BETRAG + r"\s*p\.?\s*a\.?",
        re.IGNORECASE,
    ),
    re.compile(r"Jahresrohertrag\s*:?\s*" + _ABSTAND + _BETRAG, re.IGNORECASE),
)

MONATSMIETE_MUSTER: tuple[re.Pattern[str], ...] = (
    re.compile(
        _KEINE_KALTMIETE + r"(?:Netto|Kalt)?miete" + _ABSTAND + _BETRAG
        + r"\s*(?:/|pro\s+)?\s*(?:Monat|mtl\.?|monatlich)",
        re.IGNORECASE,
    ),
    re.compile(
        _KEINE_KALTMIETE + r"monatliche?\s+(?:Netto|Kalt)?miete\s*:?" + _ABSTAND
        + _BETRAG,
        re.IGNORECASE,
    ),
)

#: Ein Hausgeld-RUECKSTAND ist kein Hausgeld, sondern eine Altlast.
_KEIN_RUECKSTAND = r"(?!r(?:ü|ue)ckstand|schuld|nachzahlung)"
HAUSGELD_MUSTER: tuple[re.Pattern[str], ...] = (
    re.compile(r"Hausgeld" + _KEIN_RUECKSTAND + _ABSTAND + _BETRAG, re.IGNORECASE),
    re.compile(r"Wohngeld" + _KEIN_RUECKSTAND + _ABSTAND + _BETRAG, re.IGNORECASE),
)

#: Die Flaecheneinheit ist PFLICHT - ohne sie ist eine Zahl keine Flaeche.
#: Sonst liest das Muster in Plauen "Groesse der Einheit: . Nr. 6" als 6 m2.
_EINHEIT = r"\s*(?:m²|m2|qm|m\s*²)"
FLAECHE_MUSTER: tuple[re.Pattern[str], ...] = (
    # "Wohnfläche: rd. 55,70 m²"  /  "Wohnfläche etwa 44,25 m²"
    re.compile(
        r"Wohnfl(?:ä|ae)che[^\n\d]{0,40}(?P<betrag>\d{1,4}(?:,\d{1,2})?)" + _EINHEIT,
        re.IGNORECASE,
    ),
    # "[1] Größe der Einheit in m²      69,32"  - Einheit steht VOR der Zahl
    re.compile(
        r"Gr(?:ö|oe)(?:ß|ss)e\s+der\s+Einheit\s+in" + _EINHEIT
        + r"\s+(?P<betrag>\d{1,4}(?:,\d{1,2})?)",
        re.IGNORECASE,
    ),
    # "laut den Angaben der Teilungserklärung: 69,32 m²"
    re.compile(
        r"Teilungserkl(?:ä|ae)rung[^\n\d]{0,20}(?P<betrag>\d{1,4}(?:,\d{1,2})?)" + _EINHEIT,
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:Wohn-?\s*(?:und\s+Nutz)?fl(?:ä|ae)chen?)\s*:?[^\n\d]{0,30}"
        r"(?P<betrag>\d{1,4}(?:,\d{1,2})?)" + _EINHEIT,
        re.IGNORECASE,
    ),
)

MEA_MUSTER: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?P<zaehler>[\d.,]+)\s*/\s*(?P<nenner>[\d.]+)\s*(?:stel\s*)?Miteigentumsanteil", re.IGNORECASE),
    re.compile(r"Miteigentumsanteile?\s*:?\s*(?P<zaehler>[\d.,]+)\s*/\s*(?P<nenner>[\d.]+)", re.IGNORECASE),
    re.compile(r"(?P<zaehler>[\d.,]+)\s*/\s*(?P<nenner>[\d.]+)\s*MEA", re.IGNORECASE),
)

#: Baujahr. Die zweite Lesart ("um 1900 errichtete") verlangt AUSDRUECKLICH
#: errichtet/erbaut - sonst liest sie in Hameln "Ausstattungszustand von 1962"
#: als Baujahr.
#: Ein Bauwort ist PFLICHT. Ohne es las das Muster in Hameln
#: "Ausstattungszustand von 1962" als Baujahr - eine Jahreszahl allein
#: sagt nichts darueber, wann gebaut wurde.
_JAHR = r"(?:1[6-9]|20)\d{2}"
BAUJAHR_MUSTER = re.compile(
    # "Baujahr: 1912"  /  "Bj. 1908"
    r"(?:(?:Baujahr|Bj\.)[^\n\d]{0,25}(?P<jahr>" + _JAHR + r")"
    # "wurde 1912 errichtet"  /  "um 1900 erbaut"  /  "im Jahr 1962 errichtet"
    r"|(?:um|ca\.|etwa|im\s+Jahre?)?\s*(?P<jahr2>" + _JAHR + r")"
    r"[^\n]{0,25}(?:errichtet|erbaut)"
    # "errichtet im Jahre 1912"  /  "erbaut um 1900"
    r"|(?:errichtet|erbaut)\s+(?:im\s+Jahre?\s+|um\s+|ca\.\s*|etwa\s+)?"
    r"(?P<jahr3>" + _JAHR + r"))",
    re.IGNORECASE,
)


def baujahr(text: str) -> tuple[int | None, str | None]:
    """Baujahr mit Fundstelle. Kein Treffer -> (None, None)."""
    treffer = BAUJAHR_MUSTER.search(text)
    if not treffer:
        return None, None
    jahr = (treffer.group("jahr") or treffer.group("jahr2")
            or treffer.group("jahr3"))
    return (int(jahr) if jahr else None), " ".join(treffer.group(0).split())

#: Ein Sanierungsjahr, kein Sanierungs-STAU und keine Verneinung dahinter.
#: Gemessen: "Sanierungen seit 1995: keine" ergab 1995 - der Satz steht
#: woertlich in altenburg_K-2-25.pdf. "Sanierungsstau seit etwa 2010"
#: ebenso; ein Stau ist das Gegenteil einer Sanierung.
SANIERUNGSJAHR_MUSTER = re.compile(
    r"(?:Sanierung|saniert|Modernisierung|modernisiert)"
    r"(?!s?(?:stau|r(?:ü|ue)ckstau|bedarf|stand))"
    r"[^\n\d]{0,25}(?P<jahr>(?:1[89]|20)\d{2})"
    r"(?![^\n]{0,12}(?:kein|nicht))",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
#  Verneinungen
# ---------------------------------------------------------------------------
#
# Vier Felder standen stumm falsch, weil die JA-Muster ihre eigene Verneinung
# mittrafen. Gemessen:
#     "Eine Innenbesichtigung erfolgte nicht."   -> innenbesichtigung = True
#     "Das Objekt ist nicht denkmalgeschuetzt."  -> denkmal = True
# Das erste kostet den Faktor 2,0 auf den Sanierungspuffer, das zweite setzt
# den Faktor 1,25 faelschlich an. Beides ist Geld.
#
# Zwei Bausteine, weil die Verneinung im Deutschen vor ODER hinter dem Wort
# stehen kann. Lookbehind braucht feste Laenge - deshalb je Wort ein eigener.
_NICHT_DAVOR = (
    r"(?<!nicht )(?<!nicht\n)(?<!kein )(?<!keine )(?<!keinen )(?<!ohne )"
)
#: Steht die Verneinung dahinter: "erfolgte nicht", "wurde nicht gewaehrt".
_NICHT_DAHINTER = r"(?!\s*(?:nicht|kein))"

#: Innenbesichtigung - steuert den Faktor 2,0 auf den Sanierungspuffer.
INNENBESICHTIGUNG_JA = re.compile(
    _NICHT_DAVOR + r"(?:Au(?:ß|ss)en-\s*und\s*Innenbesichtigung"
    r"|Innenbesichtigung\s+(?:erfolgte|fand|wurde\s+durchgef)" + _NICHT_DAHINTER
    + r"|alle\s+R(?:ä|ae)umlichkeiten[^\n]{0,60}in\s+Augenschein"
    r"|Besichtigung\s+der\s+Innenr(?:ä|ae)ume)",
    re.IGNORECASE,
)
INNENBESICHTIGUNG_NEIN = re.compile(
    r"(?:Innenbesichtigung\s+(?:erfolgte|fand|wurde)[^\n]{0,20}nicht"
    r"|keine\s+Innenbesichtigung"
    r"|nur\s+(?:eine\s+)?Au(?:ß|ss)enbesichtigung"
    r"|Innenbesichtigung\s+(?:war\s+)?nicht\s+m(?:ö|oe)glich"
    r"|Zutritt\s+(?:zur?\s+\w+\s+)?(?:wurde\s+)?(?:nicht\s+gew(?:ä|ae)hrt|verweigert)"
    r"|von\s+au(?:ß|ss)en\s+in\s+Augenschein)",
    re.IGNORECASE,
)

DENKMAL_JA = re.compile(
    _NICHT_DAVOR + r"(?:Denkmalschutz\s*:?\s*ja|Einzeldenkmal"
    r"|steht\s+unter\s+Denkmalschutz"
    r"|denkmalgesch(?:ü|ue)tzt)",
    re.IGNORECASE,
)
DENKMAL_NEIN = re.compile(
    r"(?:Denkmalschutz\s*:?\s*nein"
    r"|(?:steht|liegt)\s+nicht\s+unter\s+Denkmalschutz"
    r"|nicht\s+unter\s+Denkmalschutz\s+steht"
    r"|nicht\s+denkmalgesch(?:ü|ue)tzt"
    r"|kein\s+(?:Einzeldenkmal|Denkmalschutz)"
    r"|kein\s+denkmalgesch(?:ü|ue)tzt)",
    re.IGNORECASE,
)

VERMIETET_JA = re.compile(
    _NICHT_DAVOR
    + r"(?:Vermietungsstand\s*:?\s*vermietet"
    r"|Miet-?\s*/?\s*Pachtverh(?:ä|ae)ltnisse\s*:?\s*vermietet"
    r"|ist\s+vermietet|derzeit\s+vermietet)",
    re.IGNORECASE,
)
VERMIETET_NEIN = re.compile(
    r"(?:steht\s+leer|leerstehend|nicht\s+vermietet|unvermietet|kein\s+Mietverh(?:ä|ae)ltnis"
    r"|Leerstand)",
    re.IGNORECASE,
)

ENERGIEKLASSE_MUSTER = re.compile(
    r"Energie(?:effizienz)?klasse\s*:?\s*(?P<klasse>A\+{0,2}|[B-H])\b",
    re.IGNORECASE,
)

#: Zustands- und Mangeltexte - Grundlage fuer B.8, Sanierungsaufschlag und
#: die Warnhinweise. Werden woertlich uebernommen, nie zusammengefasst.
ZUSTANDS_UEBERSCHRIFTEN = (
    "Objektbeschreibung",
    "Besonderheiten",
    "Schäden/Mängel",
    "Schaeden/Maengel",
    "Schäden und Mängel",
    "Gesamtbeurteilung",
    "Zusammenfassung",
    "Beschaffenheit",
    "Zustand",
    "Ausstattung",
    "Besondere objektspezifische Grundstücksmerkmale",
)


def erster_treffer(
    muster: tuple[re.Pattern[str], ...],
    text: str,
    gruppe: str = "betrag",
    *,
    ausschluss: re.Pattern[str] | None = None,
    grenzen: tuple[float, float] | None = None,
):
    """Erstes Muster, das greift. Gibt (Wert, woertliches Zitat) zurueck.

    ausschluss  verwirft einen Treffer, dessen Fundstelle das Muster enthaelt -
                so faellt die Vervielfaeltigerzeile aus der Mietensuche heraus.
    grenzen     (min, max) aus config.toml. Ein Wert ausserhalb wird VERWORFEN,
                nicht zurechtgebogen: ein falscher Wert ist schlimmer als keiner.

    Kein brauchbarer Treffer -> (None, None). Es wird nichts geschaetzt.
    """
    for m in muster:
        for treffer in m.finditer(text):
            zitat = " ".join(treffer.group(0).split())
            if ausschluss is not None and ausschluss.search(zitat):
                continue
            wert = zu_zahl(treffer.group(gruppe))
            if wert is None:
                continue
            if grenzen is not None and not (grenzen[0] <= wert <= grenzen[1]):
                continue
            return wert, zitat
    return None, None


def zitat_um(text: str, muster: re.Pattern[str], zeichen: int = 300) -> str | None:
    """Woertlicher Textausschnitt um einen Treffer - fuer die Fundstelle."""
    treffer = muster.search(text)
    if not treffer:
        return None
    start = max(0, treffer.start() - zeichen // 3)
    ende = min(len(text), treffer.end() + zeichen)
    return " ".join(text[start:ende].split())


def normiere(text: str) -> str:
    """Fuer den Zitatabgleich: Unicode normieren, Leerraum vereinheitlichen."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("­", "")            # weiches Trennzeichen
    text = re.sub(r"[‐-―]", "-", text)  # verschiedene Bindestriche
    text = re.sub(r"[‘’‚‛]", "'", text)
    text = re.sub(r"[“”„‟„“]", '"', text)
    return " ".join(text.split()).lower()


# ===========================================================================
#  Trefferliste - JSON zuerst, HTML als Rueckfallebene
# ===========================================================================

MUSTER_NEXT_DATA = re.compile(
    r'<script[^>]+id="__NEXT_DATA__"[^>]*>(?P<json>.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)
MUSTER_NEXT_FLIGHT = re.compile(
    r'self\.__next_f\.push\(\s*\[\s*\d+\s*,\s*(?P<nutzlast>"(?:[^"\\]|\\.)*")\s*\]\s*\)',
    re.DOTALL,
)

# Schluesselnamen, unter denen die Seite ihre Felder fuehren kann.
#: Feldname -> Schluessel, unter denen die Quelle ihn fuehren kann.
#: Die Reihenfolge entscheidet: der erste belegte Schluessel gewinnt.
#:
#: Die Namen mit Unterstrich stammen aus dem laufenden Betrieb - der
#: Diagnosebericht schreibt mit, welche Schluessel die Trefferliste fuehrt.
#: Belegt: verkehrswert_zahl steht bei ALLEN Objekten, verkehrswert nur bei
#: knapp einem Fuenftel. Wer nur den zweiten kennt, verliert vier Fuenftel
#: der Verkehrswerte.
FELD_ALIASE: dict[str, tuple[str, ...]] = {
    "aktenzeichen": ("aktenzeichen", "az", "caseNumber", "case_number", "fileNumber",
                     "geschaeftszeichen"),
    # verkehrswert_zahl ist die Zahl, verkehrswert der Text ("35.600 €").
    # Die Zahl zuerst - sie ist haeufiger und braucht keine Deutung.
    "verkehrswert": ("verkehrswert_zahl", "verkehrswert", "marketValue", "market_value",
                     "wert", "value", "preis", "price", "estimatedValue"),
    "ort": ("ort", "stadt", "city", "location", "place", "gemeinde"),
    "plz": ("plz", "postleitzahl", "zip", "zipCode", "postalCode"),
    "strasse": ("adresse", "strasse", "straße", "street", "address"),
    "objektart": ("objekt_art", "objektart", "art", "type", "propertyType", "objekttyp",
                  "kategorie", "category"),
    "termin": ("versteigerungstermin", "termin", "terminDatum", "date", "auctionDate",
               "appointment", "datum"),
    "gericht": ("amtsgericht", "gericht", "court", "courtName"),
    "url": ("url", "link", "href", "detailUrl", "permalink"),
    "titel": ("titel", "title", "name", "bezeichnung", "headline"),
    "flaeche": ("wohnflaeche", "wohnfläche", "flaeche", "fläche", "area", "livingArea",
                "size"),
    "status": ("status", "zustand", "state", "verfahrensstand"),
    # Falle 4: aufgehobene Termine. Die Quelle fuehrt dafuer zwei
    # Wahrheitswerte - deutlich verlaesslicher als das Raten aus Text.
    "aufgehoben": ("aufgehoben", "abgesagt", "cancelled", "canceled"),
    # Die Trefferliste fuehrt einen eigenen Wahrheitswert zur Besichtigung.
    # Er landet BEWUSST NICHT auf 'innenbesichtigung': was die Quelle damit
    # genau meint, ist nicht belegt, und der Faktor 2,0 auf den
    # Sanierungspuffer haengt daran. Er wird angezeigt, nicht gerechnet.
    "besichtigung_quelle": ("besichtigung_moeglich", "besichtigung",
                            "besichtigung_möglich", "viewingPossible"),
    # Aus key und bundeslandkey laesst sich die Detailadresse bauen.
    "kennung": ("key", "slug"),
    "landkennung": ("bundeslandkey", "bundesland", "landkey"),
}

#: Ein Verkehrswert ausserhalb dieser Grenzen gilt als NICHT angegeben.
#: Belegt: es kamen Objekte mit Verkehrswert 0 an, und daraus wurde ein
#: Hoechstgebot von 0 EUR statt eines offenen Feldes.
#:
#: Grundsatz 3: der massgebliche Wert steht in config.toml unter
#: [gutachten.grenzen] verkehrswert und wird von zvgsweep durchgereicht.
#: Diese Zahlen hier sind nur der Rueckfall fuer Aufrufer ohne Konfiguration
#: (Tests, pruefe_seite.py) - sie werden ueberschrieben, nicht befolgt.
VERKEHRSWERT_GRENZEN = (500.0, 5_000_000.0)


def _durchlaufe(knoten: Any) -> Iterator[dict[str, Any]]:
    """Laeuft rekursiv durch verschachteltes JSON und liefert jedes dict."""
    if isinstance(knoten, dict):
        yield knoten
        for wert in knoten.values():
            yield from _durchlaufe(wert)
    elif isinstance(knoten, list):
        for wert in knoten:
            yield from _durchlaufe(wert)


#: Platzhalter der Serialisierung, die KEIN Wert sind. Next.js schreibt
#: fehlende Felder als "$undefined" in den Flight-Strom.
#: Belegter Anlass: 48 saechsische Objekte standen ohne Verkehrswert da,
#: weil verkehrswert_zahl = "$undefined" als vorhandener Wert galt - und
#: das danebenstehende Textfeld verkehrswert ("35.600 EUR") deshalb nie
#: geprueft wurde.
LEERE_MARKEN: frozenset[str] = frozenset({
    "$undefined", "undefined", "$null", "null", "none", "nan", "-", "--",
    "\u2014", "n/a", "k.a.", "keine angabe",
})


def _ist_leer(wert: Any) -> bool:
    """Ist das ein Nichtwert? Auch die Platzhalter der Quelle zaehlen dazu."""
    if wert is None or wert in ("", [], {}):
        return True
    if isinstance(wert, str):
        return wert.strip().lower() in LEERE_MARKEN
    return False


def _alle(eintrag: dict[str, Any], feld: str) -> Iterator[tuple[str, Any]]:
    """Alle belegten Aliaswerte eines Feldes, in der Reihenfolge der Liste.

    Der Aufrufer kann so weiterprobieren, wenn der erste Wert zwar dasteht,
    aber nicht deutbar ist.
    """
    klein = {str(k).lower(): v for k, v in eintrag.items()}
    for alias in FELD_ALIASE.get(feld, ()):
        wert = klein.get(alias.lower())
        if not _ist_leer(wert):
            yield alias, wert


def _hole(eintrag: dict[str, Any], feld: str) -> Any:
    """Holt ein Feld ueber seine bekannten Aliasnamen, ohne Ruecksicht auf Schreibweise."""
    for _alias, wert in _alle(eintrag, feld):
        return wert
    return None


def _ist_objekt(eintrag: dict[str, Any]) -> bool:
    """Sieht dieser JSON-Knoten wie ein Versteigerungsobjekt aus?

    Kennzeichen: ein Aktenzeichen UND mindestens ein weiteres Kernfeld.
    """
    if not isinstance(eintrag, dict):
        return False
    hat_az = _hole(eintrag, "aktenzeichen") is not None
    weitere = sum(
        1
        for feld in ("verkehrswert", "ort", "termin", "objektart", "url")
        if _hole(eintrag, feld) is not None
    )
    return hat_az and weitere >= 1


def _aus_json(daten: Any, land: str,
              grenzen: tuple[float, float] | None = None) -> list[dict[str, Any]]:
    """Sammelt Objekte aus einem JSON-Baum, ohne Dubletten."""
    gefunden: list[dict[str, Any]] = []
    gesehen: set[str] = set()
    for knoten in _durchlaufe(daten):
        if not _ist_objekt(knoten):
            continue
        eintrag = _aus_eintrag(knoten, land, grenzen)
        schluessel = eintrag.get("aktenzeichen") or ""
        kennung = f"{schluessel}|{eintrag.get('ort') or ''}|{eintrag.get('url') or ''}"
        if schluessel and kennung not in gesehen:
            gesehen.add(kennung)
            gefunden.append(eintrag)
    return gefunden


def _aus_eintrag(knoten: dict[str, Any], land: str,
                 grenzen: tuple[float, float] | None = None) -> dict[str, Any]:
    """Formt einen JSON-Knoten in das Objektschema um."""
    az_roh = _hole(knoten, "aktenzeichen")
    az, preis_aus_az = zerlege_preis(str(az_roh)) if az_roh is not None else ("", None)

    # Alle Aliase durchprobieren und den ersten Wert nehmen, der sich als
    # Zahl deuten laesst UND in den Grenzen liegt. Beim ersten dastehenden
    # Wert stehenzubleiben verlor den Verkehrswert immer dann, wenn die
    # Quelle in verkehrswert_zahl einen Platzhalter fuehrte ("$undefined",
    # "1", "300") und den echten Betrag daneben im Textfeld verkehrswert.
    # Ein Verkehrswert von 0 ist keine Angabe, sondern eine Luecke.
    unten, oben = grenzen or VERKEHRSWERT_GRENZEN
    verkehrswert = None
    for _alias, roh in _alle(knoten, "verkehrswert"):
        wert = zu_zahl(str(roh))
        if wert is not None and unten <= wert <= oben:
            verkehrswert = wert
            break
    if verkehrswert is None and preis_aus_az is not None \
            and unten <= preis_aus_az <= oben:
        verkehrswert = preis_aus_az

    titel = _hole(knoten, "titel")
    volltext = " ".join(
        str(v) for v in knoten.values() if isinstance(v, (str, int, float))
    )

    # Die Anschrift steht als ein Stueck da. Was das eigene Feld nicht
    # liefert, wird daraus gezogen - ein ausdruecklich gefuehrter Wert
    # schlaegt dabei immer den aus der Anschrift gelesenen.
    anschrift = zerlege_anschrift(_text(_hole(knoten, "strasse")))

    ergebnis: dict[str, Any] = {
        "aktenzeichen": az or (str(az_roh) if az_roh else ""),
        "land": land,
        "ort": _text(_hole(knoten, "ort")) or anschrift["ort"],
        "plz": _text(_hole(knoten, "plz")) or anschrift["plz"],
        "strasse": anschrift["strasse"] or _text(_hole(knoten, "strasse")),
        "objektart": _text(_hole(knoten, "objektart")),
        "verkehrswert": verkehrswert,
        "termin": _text(_hole(knoten, "termin")),
        "gericht": _text(_hole(knoten, "gericht")),
        "url": _text(_hole(knoten, "url")) or _pfad_aus_kennung(knoten),
        "titel": _text(titel),
        "flaeche": zu_zahl(str(_hole(knoten, "flaeche"))) if _hole(knoten, "flaeche") is not None else None,
        # Falle 4: die Quelle fuehrt zwei Wahrheitswerte. Einer davon reicht.
        "aufgehoben": _aufgehoben(knoten),
        "besichtigung_quelle": _wahrheitswert(_hole(knoten, "besichtigung_quelle")),
        "pdf_links": _sammle_pdf(knoten),
        "quelle": "json",
        "roh": volltext[:2000],
        # Welche Schluessel der Knoten fuehrt. Nur fuer die Diagnose: ohne
        # das laesst sich aus der Ferne nicht sagen, WARUM ein Feld leer
        # bleibt - ob die Seite es nicht liefert oder ob der Aliasname fehlt.
        "roh_schluessel": sorted(str(name) for name in knoten),
    }
    # Was die Quelle fuehrt, aber nicht durchkam. Ohne diese Rohwerte laesst
    # sich aus der Ferne nicht sagen, WARUM ein Feld leer bleibt: liefert die
    # Quelle nichts, liefert sie etwas Unbrauchbares (0, "auf Anfrage"), oder
    # kennt der Parser den Aliasnamen nicht.
    ergebnis["roh_ungenutzt"] = _ungenutzt(knoten, ergebnis)
    return ergebnis


#: Felder, deren Ausbleiben in der Diagnose erklaert werden soll.
ERKLAERBAR: tuple[str, ...] = ("verkehrswert", "ort", "plz", "gericht", "objektart",
                               "termin")


def _wahrheitswert(roh: Any) -> bool | None:
    """Deutet einen Wahrheitswert der Quelle. Nicht deutbar -> None."""
    if roh is None:
        return None
    if isinstance(roh, bool):
        return roh
    text = str(roh).strip().lower()
    if text in ("true", "ja", "1", "yes"):
        return True
    if text in ("false", "nein", "0", "no"):
        return False
    return None


#: Feld -> weitere Felder, aus deren Rohwert es gewonnen wird.
#: Ort und PLZ fuehrt die Trefferliste nicht als eigene Schluessel; sie
#: stecken in der Anschrift. Ohne diesen Verweis meldet die Diagnose
#: "kein Schluessel dafuer", obwohl die Angabe da war und nur nicht
#: zerlegt werden konnte - zwei ganz verschiedene Befunde.
ABGELEITET_AUS: dict[str, tuple[str, ...]] = {
    "ort": ("strasse",),
    "plz": ("strasse",),
}


def _ungenutzt(knoten: dict[str, Any], eintrag: dict[str, Any]) -> dict[str, str]:
    """Rohwerte der Schluessel, die da waren, aber zu keinem Feld fuehrten."""
    offen: dict[str, str] = {}
    klein = {str(name).lower(): wert for name, wert in knoten.items()}
    for feld in ERKLAERBAR:
        if eintrag.get(feld) not in (None, "", []):
            continue
        quellen = (feld,) + ABGELEITET_AUS.get(feld, ())
        for quelle in quellen:
            gefunden = False
            for alias in FELD_ALIASE.get(quelle, ()):
                if alias.lower() in klein and klein[alias.lower()] not in (None, "", [], {}):
                    roh = klein[alias.lower()]
                    offen[feld] = f"{alias}={str(roh)[:60]}"
                    gefunden = True
                    break
            if gefunden:
                break
    return offen


#: Die Trefferliste fuehrt die vollstaendige Anschrift in EINEM Feld:
#:   "Schulplatz  10, 06369 Köthen (Anhalt), OT Löbnitz"
#:   "Köthener Straße 12, 06369 Stadt Südliches Anhalt, OT Reinsdorf"
#:   "In den Liegen unten in den Birken, 06536 Südharz, Questenberg"
#: Ohne diese Zerlegung bleiben Ort und Postleitzahl leer - und damit B.6
#: bei jedem Objekt offen.
# Die Strasse ist OPTIONAL. Belegte Anschriften ohne sie:
#   "04889 Belgern-Schildau"  "04880 Trossin"
# Ohne diesen Zweig blieb der ganze Text als Strasse stehen und der Ort
# fehlte - damit auch die Einwohnerzahl und B.6.
#
# Hinter dem Ort darf mehr als ein Ortsteil folgen:
#   "., 02999 Lohsa, Driewitz, Litschen"
MUSTER_ANSCHRIFT = re.compile(
    r"(?:(?P<strasse>.*?),\s*)?(?P<plz>\d{5})\s+(?P<ort>[^,]+?)"
    r"(?:\s*,\s*(?:OT|Ortsteil)?\s*(?P<ortsteil>.+))?\s*$",
    re.IGNORECASE,
)

#: Eine "Strasse", die nur aus Satzzeichen besteht, ist keine Angabe.
#: Die Quelle setzt dort einen Punkt, wo sie nichts hat.
_NUR_ZEICHEN = re.compile(r"^[\s.,;:\-–—_/]*$")


def zerlege_anschrift(text: str | None) -> dict[str, str | None]:
    """Zerlegt eine Anschrift in Strasse, Postleitzahl, Ort und Ortsteil.

    Greift das Muster nicht, bleibt der Text unveraendert als Strasse
    stehen und alles andere ist None - es wird nichts geraten.
    """
    leer: dict[str, str | None] = {"strasse": None, "plz": None, "ort": None,
                                   "ortsteil": None}
    if not text:
        return leer

    sauber = " ".join(str(text).split())
    treffer = MUSTER_ANSCHRIFT.match(sauber)
    if not treffer:
        return {**leer, "strasse": sauber or None}

    strasse = (treffer.group("strasse") or "").strip(" ,")
    return {
        "strasse": None if _NUR_ZEICHEN.match(strasse) else strasse,
        "plz": treffer.group("plz"),
        "ort": (treffer.group("ort") or "").strip() or None,
        "ortsteil": (treffer.group("ortsteil") or "").strip() or None
        if treffer.group("ortsteil") else None,
    }


def _wahrheit(wert: Any) -> bool | None:
    """Deutet einen Wahrheitswert. Unbekannt -> None, nie False."""
    if wert is None:
        return None
    if isinstance(wert, bool):
        return wert
    text = str(wert).strip().lower()
    if text in ("true", "wahr", "ja", "yes", "1"):
        return True
    if text in ("false", "falsch", "nein", "no", "0"):
        return False
    return None


def _text(wert: Any) -> str | None:
    if wert is None:
        return None
    if isinstance(wert, (list, tuple)):
        wert = " ".join(str(w) for w in wert)
    text = " ".join(str(wert).split())
    return text or None


def _aufgehoben(knoten: dict[str, Any]) -> bool | None:
    """Falle 4: aufgehobene Termine.

    Die Quelle fuehrt dafuer 'aufgehoben' UND 'abgesagt'. Sagt einer von
    beiden ja, ist der Termin hin. Sagen beide nein, ist er es nicht.
    Schweigen bleibt None - und wird vor jeder Fahrt beim Gericht
    gegengeprueft.
    """
    werte = []
    for alias in FELD_ALIASE["aufgehoben"]:
        gefunden = {str(k).lower(): v for k, v in knoten.items()}.get(alias.lower())
        gedeutet = _wahrheit(gefunden)
        if gedeutet is not None:
            werte.append(gedeutet)
    if not werte:
        return None
    return any(werte)


def _pfad_aus_kennung(knoten: dict[str, Any]) -> str | None:
    """Baut den Pfad zur Detailseite aus Landkennung und Objektkennung.

    Die Quelle fuehrt keine fertige Adresse, wohl aber beide Bestandteile:
    'sachsen-anhalt' und '0006K0006-2024-dessau-rosslau'.
    """
    kennung = _text(_hole(knoten, "kennung"))
    land = _text(_hole(knoten, "landkennung"))
    if not kennung:
        return None
    # Kennungen enthalten Leerzeichen und Umlaute ("12 K 19-23-halberstadt",
    # "...-dessau-rosslau") - beides muss maskiert werden.
    teile = [quote(str(x), safe="") for x in ((land, kennung) if land else (kennung,)) if x]
    return "/" + "/".join(teile)


def _sammle_pdf(knoten: Any) -> list[str]:
    """Alle .pdf-Verweise aus einem Teilbaum."""
    treffer: list[str] = []
    for unter in _durchlaufe(knoten):
        for wert in unter.values():
            if isinstance(wert, str) and ".pdf" in wert.lower():
                for teil in re.findall(r"https?://[^\s\"'<>]+\.pdf[^\s\"'<>]*", wert, re.IGNORECASE):
                    if teil not in treffer:
                        treffer.append(teil)
                if wert.lower().endswith(".pdf") and wert not in treffer:
                    treffer.append(wert)
    return treffer


def next_data(html: str) -> Any | None:
    """Inhalt des __NEXT_DATA__-Skripts, falls vorhanden."""
    treffer = MUSTER_NEXT_DATA.search(html)
    if not treffer:
        return None
    try:
        return json.loads(treffer.group("json"))
    except json.JSONDecodeError:
        return None


def next_flight(html: str) -> list[Any]:
    """JSON aus den self.__next_f.push(...)-Bruchstuecken des App-Routers.

    Die Nutzlast ist ein JSON-String, der seinerseits Zeilen der Form
    "<id>:<json>" enthaelt. Es wird alles gesammelt, was sich als JSON lesen
    laesst; unlesbare Bruchstuecke werden stillschweigend uebergangen.
    """
    stuecke: list[str] = []
    for treffer in MUSTER_NEXT_FLIGHT.finditer(html):
        try:
            stuecke.append(json.loads(treffer.group("nutzlast")))
        except json.JSONDecodeError:
            continue
    if not stuecke:
        return []

    gesamt = "".join(stuecke)
    gefunden: list[Any] = []
    for zeile in gesamt.split("\n"):
        rest = zeile.split(":", 1)[1] if ":" in zeile[:12] else zeile
        rest = rest.strip()
        if not rest or rest[0] not in "[{":
            continue
        daten = _lies_json_anfang(rest)
        if daten is not None:
            gefunden.append(daten)
    return gefunden


def _lies_json_anfang(text: str) -> Any | None:
    """Liest das erste vollstaendige JSON-Gebilde am Anfang von text."""
    leser = json.JSONDecoder()
    try:
        daten, _ = leser.raw_decode(text)
        return daten
    except json.JSONDecodeError:
        return None


class _ListenLeser(HTMLParser):
    """Rueckfallebene: sammelt Verweise samt Text aus der Trefferliste."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.verweise: list[dict[str, Any]] = []
        self._aktuell: dict[str, Any] | None = None
        self._tiefe = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            if self._aktuell is not None:
                self._tiefe += 1
            return
        merkmale = dict(attrs)
        ziel = merkmale.get("href") or ""
        self._aktuell = {"url": ziel, "text": [], "titel": merkmale.get("title")}
        self._tiefe = 0

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._aktuell is not None:
            self._aktuell["text"] = " ".join(" ".join(self._aktuell["text"]).split())
            self.verweise.append(self._aktuell)
            self._aktuell = None
        elif self._aktuell is not None and self._tiefe > 0:
            self._tiefe -= 1

    def handle_data(self, daten: str) -> None:
        if self._aktuell is not None:
            self._aktuell["text"].append(daten)


def _aus_html(html: str, land: str) -> list[dict[str, Any]]:
    """Zerlegt die Trefferliste aus dem Markup. Nur Rueckfallebene."""
    leser = _ListenLeser()
    try:
        leser.feed(html)
    except Exception:  # defektes Markup soll den Lauf nicht abbrechen
        pass

    gefunden: list[dict[str, Any]] = []
    gesehen: set[str] = set()
    for verweis in leser.verweise:
        text = verweis["text"] or verweis.get("titel") or ""
        if not MUSTER_AZ.search(text):
            continue
        az, preis = zerlege_preis(text)
        if not az:
            continue
        kennung = f"{az}|{verweis['url']}"
        if kennung in gesehen:
            continue
        gesehen.add(kennung)
        gefunden.append(
            {
                "aktenzeichen": az,
                "land": land,
                "ort": _ort_aus_url(verweis["url"]),
                "plz": None,
                "strasse": None,
                "objektart": None,
                "verkehrswert": preis,
                "termin": None,
                "gericht": None,
                "url": verweis["url"] or None,
                "titel": text or None,
                "flaeche": None,
                "aufgehoben": None,
                "pdf_links": [],
                "quelle": "html",
                "roh": text[:2000],
                "roh_schluessel": [],
            }
        )
    return gefunden


def _ort_aus_url(url: str | None) -> str | None:
    """Zieht den Ort aus einem Pfad wie /sachsen/0003K0025-2024-zwickau."""
    if not url:
        return None
    teil = url.rstrip("/").rsplit("/", 1)[-1]
    stuecke = teil.split("-")
    if len(stuecke) >= 2 and stuecke[-1] and not stuecke[-1].isdigit():
        return stuecke[-1].replace("_", " ").title()
    return None


def parse_liste(html: str, land: str,
                grenzen: tuple[float, float] | None = None) -> list[dict[str, Any]]:
    """Objekte einer Trefferlistenseite.

    Reihenfolge: __NEXT_DATA__, dann die __next_f-Bruchstuecke, dann HTML.
    Die erste Ebene, die etwas liefert, gewinnt.

    grenzen sind die Plausibilitaetsgrenzen fuer den Verkehrswert. Sie
    kommen aus config.toml (Grundsatz 3); ohne Uebergabe gilt der
    Rueckfall VERKEHRSWERT_GRENZEN.
    """
    if not html:
        return []

    daten = next_data(html)
    if daten is not None:
        gefunden = _aus_json(daten, land, grenzen)
        if gefunden:
            return gefunden

    for stueck in next_flight(html):
        gefunden = _aus_json(stueck, land, grenzen)
        if gefunden:
            return gefunden

    return _aus_html(html, land)


def parse_detail(html: str, land: str | None = None) -> dict[str, Any]:
    """Felder einer Detailseite.

    Falle 1: Der KI-Analyse-Block ist teilweise Attrappe. Diese Funktion
    liefert die Rohfelder; welche Abschnitte auswertbar sind, entscheidet
    der Aufrufer anhand von [kanal] in config.toml. Deshalb wird jeder
    Abschnitt einzeln zurueckgegeben und nichts vermischt.
    """
    ergebnis: dict[str, Any] = {
        "abschnitte": {},
        "pdf_links": [],
        "json": None,
        "text": "",
        # Nur fuer die Diagnose: welche Schluessel die Detailseite fuehrt.
        "roh_schluessel": [],
    }

    daten = next_data(html)
    if daten is None:
        bruchstuecke = next_flight(html)
        daten = bruchstuecke if bruchstuecke else None
    ergebnis["json"] = daten

    if daten is not None:
        ergebnis["pdf_links"] = _sammle_pdf(daten)
        schluessel: set[str] = set()
        for knoten in _durchlaufe(daten):
            schluessel.update(str(name) for name in knoten)
        ergebnis["roh_schluessel"] = sorted(schluessel)[:200]

    text = html_zu_text(html)
    ergebnis["text"] = text
    ergebnis["abschnitte"] = _abschnitte(text)

    for treffer in re.findall(r'href="([^"]+\.pdf[^"]*)"', html, re.IGNORECASE):
        if treffer not in ergebnis["pdf_links"]:
            ergebnis["pdf_links"].append(treffer)

    return ergebnis


class _TextLeser(HTMLParser):
    """Macht aus Markup lesbaren Text, ohne Skripte und Stile."""

    UEBERSPRINGEN = {"script", "style", "noscript", "svg"}
    BLOCK = {"div", "p", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "table"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.teile: list[str] = []
        self._stumm = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.UEBERSPRINGEN:
            self._stumm += 1
        elif tag in self.BLOCK:
            self.teile.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.UEBERSPRINGEN and self._stumm:
            self._stumm -= 1
        elif tag in self.BLOCK:
            self.teile.append("\n")

    def handle_data(self, daten: str) -> None:
        if not self._stumm and daten.strip():
            self.teile.append(daten.strip())


def html_zu_text(html: str) -> str:
    leser = _TextLeser()
    try:
        leser.feed(html)
    except Exception:
        pass
    text = " ".join(leser.teile)
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text.replace(" \n ", "\n")).strip()


def _abschnitte(text: str) -> dict[str, str]:
    """Zerlegt einen Text an bekannten Ueberschriften in Abschnitte.

    Eine Ueberschrift muss WIE EINE aussehen: am Zeilenanfang stehen und
    von einem Doppelpunkt oder einem Zeilenumbruch gefolgt sein. Ohne diese
    Bedingung zerschneidet das Muster jeden Satz, in dem zufaellig ein
    Ueberschriftenwort vorkommt - und aus dem Zitat "im vorgefundenen
    Zustand nicht wirtschaftlich vermietbar" wird ein Bruchstueck.
    """
    ueberschriften = list(ZUSTANDS_UEBERSCHRIFTEN) + [
        "Allgemeine Informationen",
        "Quellen Beschreibung",
        "Gerichtsinformationen",
        "Dateien",
        "Grundbuch",
    ]
    muster = re.compile(
        r"(?:^|\n)\s*("
        + "|".join(re.escape(u) for u in sorted(ueberschriften, key=len, reverse=True))
        + r")\s*:?\s*(?=\n|$)",
        re.IGNORECASE,
    )
    stuecke = muster.split(text)
    abschnitte: dict[str, str] = {}
    for i in range(1, len(stuecke), 2):
        name = " ".join(stuecke[i].split())
        inhalt = " ".join(stuecke[i + 1].split()) if i + 1 < len(stuecke) else ""
        if name not in abschnitte:
            abschnitte[name] = inhalt
    return abschnitte
