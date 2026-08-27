"""Rechenkern und K.-o.-Regeln.

Diese Anwendung ENTSCHEIDET NICHTS. Sie rechnet, prueft das Regelwerk aus
config.toml und sagt, was fehlt. Hausgeld, Abteilung II und die WEG-Protokolle
stehen ausschliesslich im Verkehrswertgutachten - das bleibt Handarbeit.

Fuenf Grundsaetze, die dieses Modul traegt:
  1. Fehlende Angaben fuehren NIE zur Ablehnung -> Ergebnis.OFFEN,
     Status 'unvollstaendig', ab in die Handpruefung.
  2. Nie raten. Fehlt ein Feld, ist es None. Kein Schaetzen, kein Interpolieren.
  3. Alle Schwellenwerte kommen aus konfig, keiner steht hier.
  4. Jede belegte Zahl schlaegt jede geschaetzte.
  5. Keine Abhaengigkeit von Home Assistant.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from konfig import Konfig, landkuerzel


# ===========================================================================
#  Herkunft - Grundsatz 2 und 4
# ===========================================================================


class Herkunft(str, Enum):
    """Woher ein Wert stammt. Jede angezeigte Zahl traegt ihre Herkunft."""

    TREFFERLISTE = "trefferliste"
    EXPOSE = "expose"
    GUTACHTEN = "gutachten"
    TELEFON = "telefonauskunft"
    HAND = "handeintrag"
    AMTLICH = "amtlich"            # amtliches Register, z. B. Destatis GV100AD
    VORLAGE = "vorlage_ungeprueft"   # z. B. gemeinden.csv im Auslieferungszustand
    GESCHAETZT = "geschaetzt"

    @property
    def ist_belegt(self) -> bool:
        """Grundsatz 4: belegte Werte schlagen geschaetzte."""
        return self in (
            Herkunft.EXPOSE,
            Herkunft.GUTACHTEN,
            Herkunft.TELEFON,
            Herkunft.HAND,
            Herkunft.AMTLICH,
            Herkunft.TREFFERLISTE,
        )

    @property
    def rang(self) -> int:
        """Je hoeher, desto belastbarer. Fuer 'belegt schlaegt geschaetzt'.

        Die Reihenfolge folgt der Frage, WER die bessere Information hatte.
        Ganz oben steht der Mensch, der die Akte in der Hand gehabt hat -
        er hat mehr gesehen als jedes Suchmuster, und in dieser Anwendung
        entsteht ein Handeintrag ausschliesslich nach der Akteneinsicht.

        Vorher stand GUTACHTEN ueber HAND. Gemessen: der Nutzer trug nach
        der Akteneinsicht ein Hausgeld von 310 EUR ein, der naechste
        PDF-Lauf ueberschrieb es mit 95 EUR. Betroffen waren die fuenf
        Felder, die aus beiden Kanaelen kommen - abgeschlossen,
        energieklasse, hausgeld, instandhaltungsstau, ist_miete. Das
        widersprach dem Kern des Projekts: kein Gebot ohne Akteneinsicht.

        AMTLICH liegt unter GUTACHTEN, obwohl es die Bekanntmachung des
        Gerichts ist: die Zahlen werden dort mit denselben Suchmustern aus
        Freitext gezogen. Ein Fehlgriff darf nicht unkorrigierbar sein.
        """
        return {
            Herkunft.GESCHAETZT: 0,
            Herkunft.VORLAGE: 1,
            Herkunft.TREFFERLISTE: 2,
            Herkunft.EXPOSE: 3,
            Herkunft.AMTLICH: 4,
            Herkunft.GUTACHTEN: 5,
            Herkunft.TELEFON: 6,
            Herkunft.HAND: 7,
        }[self]


@dataclass(frozen=True)
class Wert:
    """Ein Objektwert mit seiner Herkunft und, wo vorhanden, dem Fundstellenzitat.

    Ein Wert ohne Zahl ist kein Fehler, sondern eine offene Tatsache.
    """

    wert: Any
    herkunft: Herkunft
    zitat: str | None = None
    seite: int | None = None

    def __bool__(self) -> bool:
        return self.wert is not None

    @property
    def ist_belegt(self) -> bool:
        return self.wert is not None and self.herkunft.ist_belegt


def besser(a: Wert | None, b: Wert | None) -> Wert | None:
    """Grundsatz 4: Jede belegte Zahl schlaegt jede geschaetzte."""
    if a is None or a.wert is None:
        return b
    if b is None or b.wert is None:
        return a
    return a if a.herkunft.rang >= b.herkunft.rang else b


def zahl(wert: Wert | None) -> float | None:
    """Der nackte Zahlenwert - oder None. Niemals ein Ersatzwert."""
    if wert is None or wert.wert is None:
        return None
    return float(wert.wert)


# ===========================================================================
#  Regelbefunde
# ===========================================================================


class Ergebnis(str, Enum):
    """Ausgang einer Regelpruefung.

    OFFEN ist ausdruecklich KEIN Nein (Grundsatz 1).
    """

    ERFUELLT = "erfuellt"
    VERLETZT = "verletzt"
    OFFEN = "offen"              # Angabe fehlt -> Handpruefung
    NICHT_ANWENDBAR = "n/a"
    WARNUNG = "warnung"          # verletzt, aber als Warnflagge gefuehrt

    @property
    def zeichen(self) -> str:
        """Haken, Kreuz oder Fragezeichen - fuer Abschnitt 6 des Dossiers."""
        return {
            Ergebnis.ERFUELLT: "[x]",
            Ergebnis.VERLETZT: "[!]",
            Ergebnis.OFFEN: "[?]",
            Ergebnis.NICHT_ANWENDBAR: "[-]",
            Ergebnis.WARNUNG: "[w]",
        }[self]


@dataclass
class Befund:
    """Das Ergebnis einer einzelnen Regel, mit Begruendung."""

    regel: str
    titel: str
    ergebnis: Ergebnis
    begruendung: str
    modus: str = "ko"
    fehlend: tuple[str, ...] = ()

    @property
    def lehnt_ab(self) -> bool:
        return self.ergebnis is Ergebnis.VERLETZT and self.modus == "ko"

    @property
    def ist_warnflagge(self) -> bool:
        return self.ergebnis is Ergebnis.WARNUNG


class Status(str, Enum):
    TREFFER = "treffer"
    BEOBACHTEN = "beobachten"
    UNVOLLSTAENDIG = "unvollstaendig"
    ABGELEHNT = "abgelehnt"


@dataclass
class Bewertung:
    """Vollstaendiges Rechenergebnis zu einem Objekt."""

    status: Status
    hoechstgebot: float | None            # auf kasse.gebotsschritt abgerundet
    hoechstgebot_roh: float | None        # auf volle Euro abgerundet
    bindende_grenze: str | None           # "kasse" | "rendite" | None
    gik: float | None                     # GIK am gesetzlichen Boden (5/10)
    rendite: float | None
    b: float | None
    b_gerechnet: float | None
    sanierungspuffer: float | None
    sanierungspuffer_quelle: str
    mindestgebot_5_10: float | None
    grenze_7_10: float | None
    sicherheitsleistung: float | None
    jahreskaltmiete: float | None
    bodenmiete: float | None
    vw_obergrenze: float | None
    kaskade: list[Befund] = field(default_factory=list)
    warnungen: list[str] = field(default_factory=list)
    fehlende_tatsachen: list[str] = field(default_factory=list)
    regelstand_hash: str | None = None
    # True, solange Hausgeld UND Ist-Miete nicht belegt sind. Steuert den
    # gestrichelten Hoechstgebot-Stempel und das leere Feld im Dossier.
    hoechstgebot_traegt_nicht: bool = True

    @property
    def renditeklasse(self) -> str | None:
        """pruefen | beobachten | ablehnen.

        KEINE Kaufreife-Note (Paragraph 15). Eine Renditeeinordnung, sonst nichts.
        """
        return self._renditeklasse

    _renditeklasse: str | None = None


# ===========================================================================
#  Grundrechnungen
# ===========================================================================


def abrunden(betrag: float, schritt: float) -> float:
    """Rundet auf ein Vielfaches von 'schritt' ab. schritt<=0 -> volle Euro."""
    if schritt is None or schritt <= 0:
        return float(math.floor(betrag))
    return float(math.floor(betrag / schritt) * schritt)


def sanierungspuffer(
    k: Konfig,
    *,
    bog_instandsetzung: float | None = None,
    stau_belegt: bool = False,
    denkmal: bool | None = None,
    innenbesichtigung: bool | None = None,
) -> tuple[float, str]:
    """Sanierungspuffer und seine Begruendung.

    B.10: Weist der Gutachter Instandsetzungskosten als boG aus, ist DAS der
    Puffer - er ersetzt die Pauschale vollstaendig und wird zum Gebot addiert.

    Sonst: Pauschale mal Zuschlaege. Die Faktoren multiplizieren sich,
    3.000 * 1,25 * 2,0 = 7.500.

    Fehlende Angaben zu Denkmal/Innenbesichtigung ziehen den Puffer NICHT
    hoch - geraten wird nicht. Sie erscheinen als offene Tatsache.
    """
    if bog_instandsetzung is not None:
        return float(bog_instandsetzung), "boG aus Gutachten (B.10)"

    basis = float(k("sanierung.puffer_bei_stau") if stau_belegt else k("sanierung.puffer_normal"))
    teile = [f"Pauschale {basis:,.0f} EUR" + (" (belegter Stau)" if stau_belegt else "")]
    puffer = basis

    if denkmal is True:
        faktor = float(k("sanierung.faktor_denkmal"))
        puffer *= faktor
        teile.append(f"x{faktor} Denkmal")
    if innenbesichtigung is False:
        faktor = float(k("sanierung.faktor_ohne_innenbesichtigung"))
        puffer *= faktor
        teile.append(f"x{faktor} keine Innenbesichtigung")

    return puffer, " ".join(teile).replace(",", ".")


def bewirtschaftungsquote(
    k: Konfig,
    *,
    stau_belegt: bool = False,
    hausgeld_monat: float | None = None,
    jahreskaltmiete: float | None = None,
) -> tuple[float, float | None, str]:
    """Gibt (angesetztes b, gerechnetes b oder None, Begruendung) zurueck.

    Die gerechnete Quote setzt Hausgeld UND Jahresmiete voraus. Liegt sie vor
    und ist sie plausibel, wird sie angesetzt (belegt schlaegt pauschal,
    Grundsatz 4); sonst gilt die Pauschale. Der Auftrag verlangt, die
    gerechnete Quote im Zweifel danebenzustellen - deshalb wird sie immer
    mitgegeben, auch wenn sie verworfen wurde.

    Ausserhalb der Grenzen aus config.toml ist die gerechnete Quote keine
    Quote mehr: uebersteigt das Hausgeld die Kaltmiete, wird (1 - b) negativ
    und mit ihm Rendite und Bodenmiete. Belegt: Hausgeld 400 EUR gegen
    Jahresmiete 2.000 EUR ergibt 1,01 und eine Rendite von minus 0,1 Prozent.
    """
    pauschale = float(k("bewirtschaftung.pauschale_stau" if stau_belegt else "bewirtschaftung.pauschale"))

    gerechnet: float | None = None
    if hausgeld_monat is not None and jahreskaltmiete:
        gerechnet = (
            hausgeld_monat * 12 * float(k("bewirtschaftung.anteil_nicht_umlagefaehig"))
            + float(k("bewirtschaftung.verwaltung_fest"))
            + float(k("bewirtschaftung.ruecklage_anteil")) * jahreskaltmiete
        ) / jahreskaltmiete

    if gerechnet is None:
        return pauschale, None, f"Pauschale {pauschale:.0%} - Hausgeld oder Miete fehlt"

    grenzen = k("bewirtschaftung.gerechnet_grenzen", None)
    if grenzen and not (float(grenzen[0]) <= gerechnet <= float(grenzen[1])):
        return pauschale, gerechnet, (
            f"Gerechnete Quote {gerechnet:.1%} liegt ausserhalb von "
            f"{float(grenzen[0]):.0%} bis {float(grenzen[1]):.0%} und ist damit keine "
            f"Quote mehr. Gerechnet wird mit der Pauschale {pauschale:.0%}; "
            "die gerechnete Zahl steht daneben, weil sie eine belegte Tatsache "
            "ueber dieses Objekt ist."
        )
    return gerechnet, gerechnet, f"Gerechnet aus Hausgeld und Miete: {gerechnet:.1%}"


def hausgeldvorrecht(k: Konfig, verkehrswert: float | None, wohnungseigentum: bool | None) -> float:
    """Paragraph 10 I Nr. 2 ZVG: 5 % des Verkehrswerts, nur bei Wohnungseigentum.

    Kein Wohnungseigentum -> 0 EUR (Fall Greiz).
    """
    if verkehrswert is None:
        return 0.0
    if k("gik.hausgeldvorrecht_nur_bei_wohnungseigentum") and not wohnungseigentum:
        return 0.0
    return float(k("gik.hausgeldvorrecht_anteil")) * float(verkehrswert)


def gesamtinvestition(
    k: Konfig,
    *,
    gebot: float,
    land: str,
    verkehrswert: float | None,
    puffer: float,
    wohnungseigentum: bool | None,
) -> tuple[float, float, bool]:
    """GIK = Gebot * (1 + Nebenkostensatz) + Sanierungspuffer + Hausgeldvorrecht.

    Gibt (GIK, angewandter Satz, Satz belegt?) zurueck.
    """
    satz, belegt = k.nebenkostensatz(land, gebot)
    hgv = hausgeldvorrecht(k, verkehrswert, wohnungseigentum)
    return gebot * (1.0 + satz) + puffer + hgv, satz, belegt


def gebot_aus_budget(k: Konfig, land: str, budget: float) -> tuple[float, float]:
    """Groesstes Gebot, dessen Gebot+Nebenkosten das Budget nicht ueberschreitet.

    Der Nebenkostensatz haengt von der Gebotshoehe ab, die Gebotshoehe vom
    Satz. Deshalb werden die Baender von oben durchprobiert und die erste in
    sich stimmige Loesung genommen.
    """
    if budget <= 0:
        return 0.0, k.nebenkostensatz(land, 0.0)[0]

    kuerzel = landkuerzel(land)
    block = k.abschnitt(f"nebenkosten.{kuerzel}")
    baender = (
        (float(k("nebenkosten.grenze_hoch")), float(block["satz_hoch"])),
        (float(k("nebenkosten.grenze_mittel")), float(block["satz_mittel"])),
        (0.0, float(block["satz_niedrig"])),
    )
    for untergrenze, satz in baender:
        gebot = budget / (1.0 + satz)
        if gebot >= untergrenze:
            return gebot, satz
    # Nicht erreichbar: das unterste Band hat die Untergrenze 0.
    return budget / (1.0 + baender[-1][1]), baender[-1][1]


def hoechstgebot_kasse(
    k: Konfig,
    *,
    land: str,
    verkehrswert: float | None,
    puffer: float,
    wohnungseigentum: bool | None,
) -> float:
    """Groesstes Gebot, bei dem die GIK die Kassengrenze nicht reisst."""
    budget = k.kassengrenze - puffer - hausgeldvorrecht(k, verkehrswert, wohnungseigentum)
    return max(0.0, gebot_aus_budget(k, land, budget)[0])


def hoechstgebot_rendite(
    k: Konfig,
    *,
    land: str,
    verkehrswert: float | None,
    puffer: float,
    wohnungseigentum: bool | None,
    jahreskaltmiete: float | None,
    b: float,
) -> float | None:
    """Groesstes Gebot, bei dem die Zielrendite noch erreicht wird.

    Ohne belegte Jahreskaltmiete gibt es keine Renditegrenze - dann None.
    Nicht schaetzen (Grundsatz 2).
    """
    if not jahreskaltmiete:
        return None
    ziel = float(k("rendite.ziel"))
    gik_max = jahreskaltmiete * (1.0 - b) / ziel
    budget = gik_max - puffer - hausgeldvorrecht(k, verkehrswert, wohnungseigentum)
    return max(0.0, gebot_aus_budget(k, land, budget)[0])


def rendite(
    k: Konfig,
    *,
    jahreskaltmiete: float | None,
    gik: float | None,
    b: float,
) -> float | None:
    """Rendite = Jahreskaltmiete * (1 - b) / GIK. Ohne Miete: None."""
    if not jahreskaltmiete or not gik:
        return None
    return jahreskaltmiete * (1.0 - b) / gik


def renditeklasse(k: Konfig, wert: float | None) -> str | None:
    """pruefen | beobachten | ablehnen. Keine Kaufreife-Note (Paragraph 15)."""
    if wert is None:
        return None
    if wert >= float(k("rendite.ziel")):
        return "pruefen"
    if wert >= float(k("rendite.untergrenze")):
        return "beobachten"
    return "ablehnen"


# ---------------------------------------------------------------------------
#  B.9 - zweigeteilt, weil der Fall Goerlitz gezeigt hat, dass (a) halten kann,
#  waehrend (b) reisst.
# ---------------------------------------------------------------------------


def bodenmiete(
    k: Konfig,
    *,
    verkehrswert: float | None,
    flaeche: float | None,
    sanierung: float,
    b: float,
) -> float | None:
    """B.9a: Kaltmiete je m2, die am gesetzlichen Boden (5/10) noetig waere.

        Bodenmiete = ziel * (faktor_boden * VW + Sanierung)
                     / ((1 - b) * 12 * Flaeche)

    Liegt sie ueber der Marktuntergrenze des Ortes, ist das Objekt am Boden
    nicht bietbar. Ohne Verkehrswert oder Flaeche: None.
    """
    if not verkehrswert or not flaeche:
        return None
    ziel = float(k("rendite.ziel"))
    faktor = float(k("boden.faktor_boden"))
    nenner = (1.0 - b) * 12.0 * float(flaeche)
    if nenner <= 0:
        return None
    return ziel * (faktor * float(verkehrswert) + sanierung) / nenner


def vw_obergrenze(k: Konfig, sanierung: float) -> float:
    """B.9b: VW <= (Kassengrenze - Sanierung) / faktor_boden.

    Der hoechste Verkehrswert, bei dem die Gesamtinvestition am gesetzlichen
    Boden noch in die Kasse passt.
    """
    return (k.kassengrenze - sanierung) / float(k("boden.faktor_boden"))


def text_nicht_abgeschlossen(k: Konfig, *texte: str | None) -> bool:
    """B.8: Findet sich in einem der Texte ein Muster fuer fehlende
    Abgeschlossenheit? (Fall Oschersleben)"""
    muster = [str(m).lower() for m in k("regeln.b8.muster_nicht_abgeschlossen")]
    for text in texte:
        if not text:
            continue
        klein = " ".join(str(text).lower().split())
        if any(m in klein for m in muster):
            return True
    return False


# ===========================================================================
#  Objekt und Gesamtbewertung
# ===========================================================================


#: Objektfeld -> Datenbankspalte, wo die Namen auseinandergehen.
FELD_ALIAS: dict[str, str] = {
    "ist_miete_jahr": "ist_miete",
    "hausgeld_monat": "hausgeld",
}


@dataclass
class Objekt:
    """Ein Versteigerungsobjekt mit allen Feldern, die das Regelwerk braucht.

    Jedes Feld darf None sein. None heisst 'nicht bekannt', nie 'nein'.
    quellen haelt je Feldnamen fest, woher der Wert stammt (quelle_je_feld).
    """

    aktenzeichen: str
    land: str
    ort: str | None = None
    plz: str | None = None
    strasse: str | None = None
    objektart: str | None = None
    gericht: str | None = None
    url: str | None = None
    termin: str | None = None

    verkehrswert: float | None = None
    flaeche: float | None = None
    wohnungseigentum: bool | None = None
    mea: str | None = None
    baujahr: int | None = None
    sanierungsjahr: int | None = None

    denkmal: bool | None = None
    innenbesichtigung: bool | None = None
    vermietet: bool | None = None
    leerstand: bool | None = None
    abgeschlossen: bool | None = None
    energieklasse: str | None = None

    ist_miete_jahr: float | None = None
    hausgeld_monat: float | None = None
    bog_instandsetzung: float | None = None
    vervielfaeltiger: float | None = None
    instandhaltungsstau: bool | None = None

    weg_protokolle_eingesehen: bool | None = None
    ruecklage_eingesehen: bool | None = None
    abt_ii: str | None = None
    aufgehoben: bool | None = None

    zustandstext: str | None = None
    gutachtenzitat: str | None = None
    einwohner: int | None = None

    quellen: dict[str, Herkunft] = field(default_factory=dict)

    def herkunft(self, feld: str) -> Herkunft | None:
        """Herkunft eines Feldes.

        Datenbankspalte und Objektfeld heissen nicht ueberall gleich
        (ist_miete <-> ist_miete_jahr). Beide Schreibweisen werden erkannt,
        damit eine belegte Herkunft nicht daran verlorengeht.
        """
        gefunden = self.quellen.get(feld)
        if gefunden is None:
            gefunden = self.quellen.get(FELD_ALIAS.get(feld, ""))
        return gefunden

    @property
    def ist_wohnungseigentum(self) -> bool | None:
        """Wohnungseigentum? Aus dem Feld, sonst aus der Objektart erschlossen."""
        return wohnungseigentum_aus(self.wohnungseigentum, self.objektart)


#: Objektarten, die auf Wohnungseigentum schliessen lassen, und solche, die
#: es ausschliessen. Alles andere bleibt offen - geraten wird nichts.
ART_WOHNUNGSEIGENTUM: tuple[str, ...] = (
    "eigentumswohnung", "wohnungseigentum", "etw", "wohnung",
)
ART_KEIN_WOHNUNGSEIGENTUM: tuple[str, ...] = (
    "einfamilienhaus", "reihenhaus", "wohnhaus", "mehrfamilienhaus",
    "grundstueck", "grundstück",
)


def wohnungseigentum_aus(feld: bool | int | None, objektart: str | None) -> bool | None:
    """Wohnungseigentum aus dem Feld, sonst aus der Objektart erschlossen.

    Diese eine Herleitung gilt ueberall. Rechnete das Dossier anders als die
    Rangliste, stuende dort ein anderes Hoechstgebot - beim Hausgeldvorrecht
    macht das bis zu 5 Prozent des Verkehrswerts aus.

    Laesst sich beides nicht sagen, bleibt es None - das Hausgeldvorrecht
    wird dann als offene Tatsache gefuehrt und nicht angenommen.
    """
    if feld is not None:
        return bool(feld)
    if not objektart:
        return None
    art = str(objektart).lower()
    if any(w in art for w in ART_KEIN_WOHNUNGSEIGENTUM):
        return False
    if any(w in art for w in ART_WOHNUNGSEIGENTUM):
        return True
    return None


def jahreskaltmiete(k: Konfig, objekt: Objekt) -> tuple[float | None, str]:
    """Jahreskaltmiete und ihre Herleitung.

    Drei Wege, in dieser Reihenfolge:
      1. Ist-Miete im Klartext (Chemnitz).
      2. Verkehrswert / Rohertragsvervielfaeltiger (Plauen).
      3. Kein Weg -> None. Es wird NICHT geschaetzt.

    B.7: Steht die Wohnung leer, wird der Mietansatz halbiert.
    """
    miete: float | None = None
    weg = "keine belegte Miete"

    if objekt.ist_miete_jahr:
        miete, weg = float(objekt.ist_miete_jahr), "Ist-Miete im Klartext"
    elif objekt.vervielfaeltiger and objekt.verkehrswert:
        miete = float(objekt.verkehrswert) / float(objekt.vervielfaeltiger)
        weg = (
            f"Verkehrswert {objekt.verkehrswert:,.0f} / Vervielfaeltiger "
            f"{objekt.vervielfaeltiger}".replace(",", ".")
        )

    if miete is not None and objekt.leerstand and k("regeln.b7.aktiv"):
        faktor = float(k("regeln.b7.faktor"))
        miete *= faktor
        weg += f", B.7 Leerstand x{faktor}"

    return miete, weg


def _befund(k: Konfig, name: str, ergebnis: Ergebnis, begruendung: str, fehlend: tuple[str, ...] = ()) -> Befund:
    """Baut einen Befund und beruecksichtigt den Modus aus der Konfiguration.

    Steht eine Regel auf modus='warnung', wird aus VERLETZT eine WARNUNG -
    so ist B.1 bis zur Entscheidung des Nutzers eine Flagge, kein Ausschluss.
    """
    block = k.regel(name)
    modus = str(block.get("modus", "ko"))
    titel = str(block.get("titel", name.upper()))
    if ergebnis is Ergebnis.VERLETZT and modus == "warnung":
        ergebnis = Ergebnis.WARNUNG
    return Befund(
        regel=name.upper(),
        titel=titel,
        ergebnis=ergebnis,
        begruendung=begruendung,
        modus=modus,
        fehlend=fehlend,
    )


def _ebenenhinweis(ebene: str) -> str:
    """Sagt, auf welcher Ebene der Referenzwert gilt.

    Ein Landeswert ist keine Angabe ueber DIESEN Ort. Er darf benutzt
    werden, aber niemals unbemerkt: sonst liest sich ein grober Wert wie
    ein ortsscharfer.
    """
    if ebene == "land":
        return " (Landeswert, NICHT ortsscharf)"
    return ""


def zahl_de(betrag: float | None, stellen: int = 0) -> str:
    """Eine Zahl in deutscher Schreibweise, ohne Waehrungszeichen.

    Bisher wurde der ganze Satz durch replace(",", ".") geschickt, um den
    Tausendertrenner zu drehen. Das traf auch die Kommas IM SATZ:
    "Zuschlagsfaehig, aber ein Glaeubiger" wurde zu "Zuschlagsfaehig. aber".
    Hier wird nur die Zahl angefasst.
    """
    if betrag is None:
        return "?"
    return f"{betrag:,.{stellen}f}".replace(",", "\u00a0").replace(".", ",").replace("\u00a0", ".")


def _ist_belegt(objekt: Objekt, feld: str, wert: Any) -> bool:
    """Traegt dieser Wert? Zahl vorhanden UND Herkunft belegt.

    Grundsatz 2: eine Zahl ohne festgehaltene Herkunft ist keine belegte
    Zahl. Wer sie gesetzt hat, ist dann nicht nachvollziehbar - und genau
    daran haengt der Hoechstgebot-Stempel und das Feld in Abschnitt 0 des
    Dossiers.
    """
    if not wert:
        return False
    herkunft = objekt.herkunft(feld)
    return bool(herkunft and herkunft.ist_belegt)


def bewerte(
    objekt: Objekt,
    k: Konfig,
    *,
    marktuntergrenze: float | None = None,
    marktuntergrenze_belegt: bool = False,
    marktuntergrenze_ebene: str = "",
) -> Bewertung:
    """Vollstaendige Bewertung eines Objekts.

    Reihenfolge der Statusfindung:
      1. Reisst eine aktive K.-o.-Regel -> 'abgelehnt'.
      2. Ist irgendeine Regel OFFEN     -> 'unvollstaendig' (Grundsatz 1).
      3. Sonst entscheidet die Renditeklasse.
    """
    kaskade: list[Befund] = []
    warnungen: list[str] = []
    fehlend: list[str] = []

    vw = objekt.verkehrswert
    flaeche = objekt.flaeche
    we = objekt.ist_wohnungseigentum

    # --- Sanierungspuffer (B.10) -------------------------------------------
    puffer, puffer_quelle = sanierungspuffer(
        k,
        bog_instandsetzung=objekt.bog_instandsetzung,
        stau_belegt=bool(objekt.instandhaltungsstau),
        denkmal=objekt.denkmal,
        innenbesichtigung=objekt.innenbesichtigung,
    )
    kaskade.append(
        _befund(k, "b10", Ergebnis.ERFUELLT if objekt.bog_instandsetzung else Ergebnis.NICHT_ANWENDBAR,
                f"Sanierungspuffer {puffer:,.0f} EUR - {puffer_quelle}".replace(",", "."))
    )
    if objekt.innenbesichtigung is None:
        fehlend.append("Innenbesichtigung (Faktor 2,0 auf den Puffer)")
    if objekt.denkmal is None:
        fehlend.append("Denkmalschutz (Faktor 1,25 auf den Puffer)")

    # --- Miete und Bewirtschaftungsquote -----------------------------------
    miete, mietweg = jahreskaltmiete(k, objekt)
    b, b_gerechnet, b_weg = bewirtschaftungsquote(
        k,
        stau_belegt=bool(objekt.instandhaltungsstau),
        hausgeld_monat=objekt.hausgeld_monat,
        jahreskaltmiete=miete,
    )
    if b_gerechnet is not None and b_gerechnet != b:
        warnungen.append(b_weg)

    # --- Gesetzliche Grenzen ------------------------------------------------
    boden = float(vw) * float(k("zvg.grenze_5_10")) if vw else None
    grenze_7_10 = float(vw) * float(k("zvg.grenze_7_10")) if vw else None
    sicherheit = float(vw) * float(k("zvg.sicherheitsleistung_anteil")) if vw else None

    # --- GIK am gesetzlichen Boden -----------------------------------------
    gik_boden: float | None = None
    nk_belegt = True
    if boden is not None:
        gik_boden, _satz, nk_belegt = gesamtinvestition(
            k, gebot=boden, land=objekt.land, verkehrswert=vw,
            puffer=puffer, wohnungseigentum=we,
        )
    if not nk_belegt:
        warnungen.append(
            f"Nebenkostensatz fuer {objekt.land} ist aus der Grunderwerbsteuer "
            "fortgeschrieben, nicht belegt. Vor dem Gebot beim Amtsgericht gegenpruefen."
        )

    # --- Hoechstgebot -------------------------------------------------------
    hg_kasse = hoechstgebot_kasse(k, land=objekt.land, verkehrswert=vw, puffer=puffer, wohnungseigentum=we)
    hg_rendite = hoechstgebot_rendite(
        k, land=objekt.land, verkehrswert=vw, puffer=puffer,
        wohnungseigentum=we, jahreskaltmiete=miete, b=b,
    )
    if hg_rendite is not None and hg_rendite < hg_kasse:
        hg_roh, bindend = hg_rendite, "rendite"
    else:
        hg_roh, bindend = hg_kasse, "kasse"

    # Deckel am Verkehrswert. Ohne ihn haengt die Kassenrechnung gar nicht am
    # Objekt: faellt kein Hausgeldvorrecht an, waere das Hoechstgebot fuer
    # jedes Objekt dasselbe - auch fuer eines mit 2.700 EUR Verkehrswert.
    deckel_anteil = float(k("kasse.hoechstgebot_deckel_vw", 0.0))
    if vw and deckel_anteil > 0:
        deckel = deckel_anteil * float(vw)
        if deckel < hg_roh:
            hg_roh, bindend = deckel, "verkehrswert"

    hoechstgebot_roh: float | None = abrunden(hg_roh, 0)                     # volle Euro
    hoechstgebot: float | None = abrunden(hg_roh, float(k("kasse.gebotsschritt")))

    # Ein Hoechstgebot von 0 EUR ist kein Gebot, sondern die Aussage "mit
    # dieser Kasse geht hier nichts". Das gehoert als leeres Feld dargestellt
    # und nicht als Zahl - sonst steht in der Rangliste ein Gebot von 0 EUR,
    # als waere das ein Angebot (Grundsatz 2).
    # Belegter Anlass: bei hohem Verkehrswert uebersteigt allein das
    # Hausgeldvorrecht (5 Prozent) die gesamte Kassengrenze.
    if hoechstgebot is not None and hoechstgebot <= 0:
        hoechstgebot = hoechstgebot_roh = None
        warnungen.append(
            "Mit dieser Kasse ist hier kein Gebot moeglich: Sanierungspuffer und "
            "Hausgeldvorrecht allein uebersteigen bereits die Kassengrenze von "
            f"{k.kassengrenze:,.0f} EUR.".replace(",", ".")
        )

    rend = rendite(k, jahreskaltmiete=miete, gik=gik_boden, b=b)
    klasse = renditeklasse(k, rend)

    # --- B.1  Hausgeld gegen Kaltmiete (Warnflagge, siehe config.toml) -----
    if k.regel("b1").get("aktiv"):
        if objekt.hausgeld_monat is None or not miete:
            kaskade.append(_befund(k, "b1", Ergebnis.OFFEN,
                "Hausgeld und/oder Ist-Miete nicht belegt. Beides steht nur im "
                "Gutachten oder beim Verwalter.",
                fehlend=("Hausgeld", "Ist-Miete")))
            fehlend.append("Hausgeld (B.1)")
        else:
            quote = (objekt.hausgeld_monat * 12) / miete
            schwelle = float(k("regeln.b1.schwelle"))
            zusatz = f" Gerechnete Bewirtschaftungsquote: {b_gerechnet:.1%}." if b_gerechnet is not None else ""
            kaskade.append(_befund(k, "b1",
                Ergebnis.ERFUELLT if quote <= schwelle else Ergebnis.VERLETZT,
                f"Hausgeld {quote:.1%} der Kaltmiete (Schwelle {schwelle:.0%}).{zusatz}"))

    # --- B.2  Gesamtinvestition <= Kassengrenze ----------------------------
    if k.regel("b2").get("aktiv"):
        if gik_boden is None:
            kaskade.append(_befund(k, "b2", Ergebnis.OFFEN,
                "Kein Verkehrswert - Gesamtinvestition nicht berechenbar.",
                fehlend=("Verkehrswert",)))
            fehlend.append("Verkehrswert (B.2)")
        elif gik_boden <= k.kassengrenze:
            kaskade.append(_befund(k, "b2", Ergebnis.ERFUELLT,
                f"GIK am gesetzlichen Boden {gik_boden:,.0f} EUR <= Kasse "
                f"{k.kassengrenze:,.0f} EUR.".replace(",", ".")))
        else:
            luecke = gik_boden - k.kassengrenze
            kaskade.append(_befund(k, "b2", Ergebnis.VERLETZT,
                f"GIK am gesetzlichen Boden {gik_boden:,.0f} EUR uebersteigt die Kasse "
                f"({k.kassengrenze:,.0f} EUR) um {luecke:,.0f} EUR. Im ersten Termin "
                f"gibt es kein zulaessiges Gebot.".replace(",", ".")))

    # --- B.3  Ist-Miete belegt ---------------------------------------------
    if k.regel("b3").get("aktiv"):
        belegt = objekt.herkunft("ist_miete_jahr")
        if miete and belegt and belegt.ist_belegt:
            kaskade.append(_befund(k, "b3", Ergebnis.ERFUELLT,
                f"Jahreskaltmiete {miete:,.0f} EUR - {mietweg} ({belegt.value}).".replace(",", ".")))
        elif miete:
            kaskade.append(_befund(k, "b3", Ergebnis.OFFEN,
                f"Jahreskaltmiete {zahl_de(miete)} EUR hergeleitet ({mietweg}), aber ohne "
                "belegte Herkunft. Wer die Zahl gesetzt hat, ist nicht festgehalten.",
                fehlend=("Ist-Miete",)))
            fehlend.append("Ist-Miete (B.3)")
        else:
            kaskade.append(_befund(k, "b3", Ergebnis.OFFEN,
                "Keine belegte Ist-Miete. Weder Klartext noch Vervielfaeltiger vorhanden.",
                fehlend=("Ist-Miete",)))
            fehlend.append("Ist-Miete (B.3)")

    # --- B.4  Ruecklage und WEG-Protokolle ---------------------------------
    if k.regel("b4").get("aktiv"):
        if objekt.weg_protokolle_eingesehen and objekt.ruecklage_eingesehen:
            kaskade.append(_befund(k, "b4", Ergebnis.ERFUELLT, "Protokolle und Ruecklage eingesehen."))
        elif objekt.weg_protokolle_eingesehen is False or objekt.ruecklage_eingesehen is False:
            kaskade.append(_befund(k, "b4", Ergebnis.VERLETZT, "Einsicht ausdruecklich nicht erfolgt."))
        else:
            kaskade.append(_befund(k, "b4", Ergebnis.OFFEN,
                f"Ruecklage und WEG-Protokolle der letzten {k('regeln.b4.jahre')} Jahre "
                "noch nicht eingesehen. Nur vor Ort beim Amtsgericht oder beim Verwalter.",
                fehlend=("WEG-Protokolle", "Ruecklage")))
            fehlend.append("WEG-Protokolle und Ruecklage (B.4)")

    # --- B.5  Energieeffizienzklasse ---------------------------------------
    if k.regel("b5").get("aktiv"):
        verboten = [str(x).upper() for x in k("regeln.b5.verboten")]
        if not objekt.energieklasse:
            kaskade.append(_befund(k, "b5", Ergebnis.OFFEN, "Keine Energieeffizienzklasse bekannt.",
                                   fehlend=("Energieklasse",)))
            fehlend.append("Energieklasse (B.5)")
        elif objekt.energieklasse.upper() in verboten:
            kaskade.append(_befund(k, "b5", Ergebnis.VERLETZT,
                f"Energieeffizienzklasse {objekt.energieklasse.upper()} liegt bei oder unter F."))
        else:
            kaskade.append(_befund(k, "b5", Ergebnis.ERFUELLT,
                f"Energieeffizienzklasse {objekt.energieklasse.upper()}."))

    # --- B.6  Gemeindegroesse ----------------------------------------------
    if k.regel("b6").get("aktiv"):
        mindest = int(k("regeln.b6.mindest_einwohner"))
        if objekt.einwohner is None:
            kaskade.append(_befund(k, "b6", Ergebnis.OFFEN,
                f"Einwohnerzahl von {objekt.ort or 'unbekanntem Ort'} nicht hinterlegt. "
                "Ergaenzen in gemeinden.csv.", fehlend=("Einwohnerzahl",)))
            fehlend.append("Einwohnerzahl (B.6)")
        elif objekt.einwohner >= mindest:
            kaskade.append(_befund(k, "b6", Ergebnis.ERFUELLT,
                f"{objekt.ort}: {objekt.einwohner:,} Einwohner.".replace(",", ".")))
        else:
            kaskade.append(_befund(k, "b6", Ergebnis.VERLETZT,
                f"{objekt.ort}: {zahl_de(objekt.einwohner)} Einwohner, "
                f"unter {zahl_de(mindest)}."))

    # --- B.7  Leerstand (Rechenschritt, kein K.o.) -------------------------
    if k.regel("b7").get("aktiv"):
        if objekt.leerstand:
            kaskade.append(_befund(k, "b7", Ergebnis.ERFUELLT,
                f"Leerstand belegt - Mietansatz mit Faktor {k('regeln.b7.faktor')} angesetzt."))
        elif objekt.leerstand is None:
            kaskade.append(_befund(k, "b7", Ergebnis.OFFEN, "Vermietungsstand unbekannt.",
                                   fehlend=("Vermietungsstand",)))
            fehlend.append("Vermietungsstand (B.7)")
        else:
            kaskade.append(_befund(k, "b7", Ergebnis.NICHT_ANWENDBAR, "Kein Leerstand."))

    # --- B.8  Abgeschlossenheit --------------------------------------------
    if k.regel("b8").get("aktiv"):
        if we is False:
            kaskade.append(_befund(k, "b8", Ergebnis.NICHT_ANWENDBAR,
                "Kein Wohnungseigentum - Abgeschlossenheit nicht einschlaegig."))
        elif text_nicht_abgeschlossen(k, objekt.zustandstext, objekt.gutachtenzitat, objekt.objektart):
            kaskade.append(_befund(k, "b8", Ergebnis.VERLETZT,
                "Text nennt die Wohnung nicht in sich abgeschlossen."))
        elif objekt.abgeschlossen is True:
            kaskade.append(_befund(k, "b8", Ergebnis.ERFUELLT, "Abgeschlossenheit belegt."))
        else:
            kaskade.append(_befund(k, "b8", Ergebnis.OFFEN,
                "Abgeschlossenheit nicht belegt. Abgeschlossenheitsbescheinigung liegt "
                "der Teilungserklaerung bei - Akteneinsicht.", fehlend=("Abgeschlossenheit",)))
            fehlend.append("Abgeschlossenheit (B.8)")

    # --- B.9a Bodenmiete, B.9b VW-Obergrenze -------------------------------
    boden_miete = bodenmiete(k, verkehrswert=vw, flaeche=flaeche, sanierung=puffer, b=b)
    vw_grenze = vw_obergrenze(k, puffer)

    if k.regel("b9").get("aktiv"):
        if boden_miete is None:
            kaskade.append(_befund(k, "b9", Ergebnis.OFFEN,
                "B.9a: Verkehrswert oder Wohnflaeche fehlt.", fehlend=("Verkehrswert", "Wohnflaeche")))
            fehlend.append("Wohnflaeche oder Verkehrswert (B.9a)")
        elif marktuntergrenze is None:
            kaskade.append(_befund(k, "b9", Ergebnis.OFFEN,
                f"B.9a: Bodenmiete {boden_miete:.2f} EUR/m2 - keine belegte Marktuntergrenze "
                f"fuer {objekt.ort or 'den Ort'} hinterlegt. Wird NICHT geschaetzt.",
                fehlend=("Marktuntergrenze",)))
            fehlend.append(f"Marktuntergrenze fuer {objekt.ort or 'den Ort'} (B.9a)")
        elif boden_miete <= marktuntergrenze:
            hinweis = "" if marktuntergrenze_belegt else " (Referenzwert NICHT belegt)"
            kaskade.append(_befund(k, "b9", Ergebnis.ERFUELLT,
                f"B.9a haelt: Bodenmiete {boden_miete:.2f} <= Marktuntergrenze "
                f"{marktuntergrenze:.2f} EUR/m2{_ebenenhinweis(marktuntergrenze_ebene)}"
                f"{hinweis}."))
        else:
            kaskade.append(_befund(k, "b9", Ergebnis.VERLETZT,
                f"B.9a reisst: Bodenmiete {boden_miete:.2f} > Marktuntergrenze "
                f"{marktuntergrenze:.2f} EUR/m2"
                f"{_ebenenhinweis(marktuntergrenze_ebene)}. "
                "Am gesetzlichen Boden nicht bietbar."))

        if vw is None:
            kaskade.append(_befund(k, "b9", Ergebnis.OFFEN, "B.9b: Kein Verkehrswert.",
                                   fehlend=("Verkehrswert",)))
        elif vw <= vw_grenze:
            kaskade.append(_befund(k, "b9", Ergebnis.ERFUELLT,
                f"B.9b haelt: Verkehrswert {vw:,.0f} <= Obergrenze {vw_grenze:,.0f} EUR.".replace(",", ".")))
        else:
            kaskade.append(_befund(k, "b9", Ergebnis.VERLETZT,
                f"B.9b reisst: Verkehrswert {vw:,.0f} EUR uebersteigt die Obergrenze "
                f"{vw_grenze:,.0f} EUR bei {puffer:,.0f} EUR Sanierung.".replace(",", ".")))

    # --- B.11 Hoechstgebot gegen die gesetzlichen Grenzen -------------------
    # Beide Zahlen wurden bisher gerechnet und von keiner Regel gelesen.
    if k.regel("b11").get("aktiv"):
        if hoechstgebot is None or boden is None:
            kaskade.append(_befund(k, "b11", Ergebnis.NICHT_ANWENDBAR,
                "Ohne Verkehrswert oder ohne moegliches Gebot nicht pruefbar."))
        elif hoechstgebot < boden:
            luecke = boden - hoechstgebot
            kaskade.append(_befund(k, "b11", Ergebnis.WARNUNG,
                f"Hoechstgebot {zahl_de(hoechstgebot)} EUR liegt {zahl_de(luecke)} EUR unter "
                f"der 5/10-Grenze ({zahl_de(boden)} EUR). Im ERSTEN Termin ist kein Gebot "
                "zuschlagsfaehig (Paragraph 85a ZVG) - erst der zweite Termin kommt "
                "in Betracht."))
        elif grenze_7_10 is not None and hoechstgebot < grenze_7_10:
            kaskade.append(_befund(k, "b11", Ergebnis.ERFUELLT,
                f"Hoechstgebot {zahl_de(hoechstgebot)} EUR liegt zwischen 5/10 "
                f"({zahl_de(boden)}) und 7/10 ({zahl_de(grenze_7_10)} EUR). Zuschlagsfaehig, "
                "aber ein Glaeubiger kann die Versagung beantragen "
                "(Paragraph 74a ZVG)."))
        else:
            kaskade.append(_befund(k, "b11", Ergebnis.ERFUELLT,
                f"Hoechstgebot {zahl_de(hoechstgebot)} EUR erreicht die 7/10-Grenze "
                f"({zahl_de(grenze_7_10)} EUR) - kein Versagungsantrag nach "
                "Paragraph 74a moeglich."))

    # --- Aufgehobener Termin (Falle 4) -------------------------------------
    if objekt.aufgehoben:
        warnungen.append("Termin ist als aufgehoben markiert. Vor jeder Fahrt beim Gericht gegenpruefen.")

    # --- Objektart (Falle 3) ------------------------------------------------
    # Eine FEHLENDE Objektart ist etwas anderes als eine wertlose. Beide
    # fuehren in die Handpruefung, aber nur die zweite ist eine Warnung.
    wertlos = [str(x).lower() for x in k("kanal.objektart_wertlos") if str(x).strip()]
    art = (objekt.objektart or "").strip()
    if not art:
        fehlend.append("Objektart")
    elif any(w in art.lower() for w in wertlos):
        warnungen.append(
            f"Objektart '{art}' ist wertlos - immer Handpruefung. "
            "In Greiz steckte dahinter ein Wohnhaus."
        )
        fehlend.append("Objektart")

    # --- Status -------------------------------------------------------------
    # Beide Felder werden GLEICH streng geprueft: Wert vorhanden UND Herkunft
    # belegt. Vorher stand beim Hausgeld nur die Anwesenheit - ein
    # geschaetzter Wert machte den Stempel tragfaehig und fuellte das Feld,
    # das Paragraph 10 ausdruecklich leer laesst.
    hausgeld_belegt = _ist_belegt(objekt, "hausgeld_monat", objekt.hausgeld_monat)
    miete_belegt = _ist_belegt(objekt, "ist_miete_jahr", miete)
    traegt_nicht = not (hausgeld_belegt and miete_belegt)

    if any(befund.lehnt_ab for befund in kaskade):
        status = Status.ABGELEHNT
    elif any(befund.ergebnis is Ergebnis.OFFEN for befund in kaskade):
        status = Status.UNVOLLSTAENDIG
    elif klasse == "pruefen":
        status = Status.TREFFER
    elif klasse == "beobachten":
        status = Status.BEOBACHTEN
    elif klasse is None:
        # Keine Rendite, weil keine Miete bekannt ist - das ist eine LUECKE,
        # kein Nein (Grundsatz 1). Vorher fiel dieser Fall in denselben Zweig
        # wie eine zu niedrige Rendite und wurde abgelehnt, ohne dass eine
        # Regel verletzt war und ohne dass eine offene Tatsache dastand.
        status = Status.UNVOLLSTAENDIG
        if "Ist-Miete (B.3)" not in fehlend:
            fehlend.append("Ist-Miete (Rendite nicht berechenbar)")
    else:
        status = Status.ABGELEHNT

    for befund in kaskade:
        if befund.ist_warnflagge:
            warnungen.append(f"{befund.regel} als Warnflagge: {befund.begruendung}")

    bewertung = Bewertung(
        status=status,
        hoechstgebot=hoechstgebot,
        hoechstgebot_roh=hoechstgebot_roh,
        bindende_grenze=bindend,
        gik=gik_boden,
        rendite=rend,
        b=b,
        b_gerechnet=b_gerechnet,
        sanierungspuffer=puffer,
        sanierungspuffer_quelle=puffer_quelle,
        mindestgebot_5_10=boden,
        grenze_7_10=grenze_7_10,
        sicherheitsleistung=sicherheit,
        jahreskaltmiete=miete,
        bodenmiete=boden_miete,
        vw_obergrenze=vw_grenze,
        kaskade=kaskade,
        warnungen=warnungen,
        fehlende_tatsachen=fehlend,
        regelstand_hash=k.datei_hash,
        hoechstgebot_traegt_nicht=traegt_nicht,
    )
    bewertung._renditeklasse = klasse
    return bewertung
