"""Dossier-Generator.

Aus Datenbank plus Vorlage entsteht ein Markdown, das man ausdruckt und mit
ins Gericht nimmt. Der Aufbau folgt den vier von Hand gebauten Dossiers -
das ist die Spezifikation.

Zwei Vorgaben, die nicht verhandelbar sind:

  1. Das Hoechstgebotsfeld in Abschnitt 0 bleibt LEER, solange Hausgeld und
     Ist-Miete nicht belegt sind, mit dem Vermerk, dass es nach der
     Akteneinsicht von Hand einzutragen ist.
  2. Jede Zahl in Abschnitt 2 traegt ihre Quelle.

Fliesstexte - Risiken, Einordnungen - kommen vom Sprachmodell, gespeist aus
Datenbankfeldern und dem woertlichen Gutachtenzitat. Nichts hinzuerfinden,
jede Aussage auf ein Feld oder ein Zitat zurueckfuehrbar. Ist kein Modell
verfuegbar, bleiben diese Abschnitte bei den belegten Tatsachen.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from db import Ablage, json_feld
from konfig import Konfig

log = logging.getLogger("zvg.dossier")

HAFTUNG = """---

## Haftungsausschluss

Diese Zusammenstellung ist eine Rechenhilfe, keine Beratung. Sie ersetzt weder
die Einsicht in das Verkehrswertgutachten und die Grundakte noch eine Rechts-
oder Steuerberatung. Alle Angaben ohne Gewähr.

**Diese Anwendung entscheidet nichts.** Hausgeld, Abteilung II und die
WEG-Protokolle stehen ausschließlich im Verkehrswertgutachten, das meist nur
vor Ort beim Amtsgericht einzusehen ist. Das bleibt Handarbeit.

**Kein Gebot ohne Akteneinsicht.**
"""


def _euro(wert: Any, nachkomma: int = 0) -> str:
    """Betrag deutsch. None wird zu einem Gedankenstrich, nie zu einer Null."""
    if wert is None:
        return "—"
    text = f"{float(wert):,.{nachkomma}f}"
    return text.replace(",", " ").replace(".", ",").replace(" ", ".") + " €"


def _zahl(wert: Any, nachkomma: int = 2, einheit: str = "") -> str:
    if wert is None:
        return "—"
    text = f"{float(wert):,.{nachkomma}f}".replace(",", " ").replace(".", ",").replace(" ", ".")
    return f"{text} {einheit}".strip()


def _prozent(wert: Any, nachkomma: int = 1) -> str:
    if wert is None:
        return "—"
    return f"{float(wert) * 100:.{nachkomma}f}".replace(".", ",") + " %"


def _ja_nein(wert: Any) -> str:
    if wert is None:
        return "unbekannt"
    return "ja" if wert else "nein"


def _quelle(quellen: dict[str, str], feld: str) -> str:
    herkunft = quellen.get(feld)
    if not herkunft:
        return "_keine Quelle_"
    if herkunft in ("vorlage_ungeprueft", "geschaetzt"):
        return f"**{herkunft} — nicht belegt**"
    return herkunft


def _lade(ablage: Ablage, objekt_id: int) -> Any:
    return ablage.eine(
        "SELECT o.*, b.* FROM objekt o"
        "  LEFT JOIN bewertung b ON b.id ="
        "    (SELECT max(id) FROM bewertung WHERE objekt_id = o.id)"
        " WHERE o.id = ?", objekt_id
    )


def erzeuge(k: Konfig, ablage: Ablage, objekt_id: int, modell: Any = None) -> str:
    """Baut das vollstaendige Dossier als Markdown."""
    z = _lade(ablage, objekt_id)
    if z is None:
        return "# Nicht gefunden\n\nKein Objekt mit dieser Nummer.\n"

    quellen: dict[str, str] = json_feld(z["quelle_je_feld"], {})
    kaskade: list[dict[str, Any]] = json_feld(z["kaskade"], [])
    warnungen: list[str] = json_feld(z["warnungen"], [])
    fehlend: list[str] = json_feld(z["fehlend"], [])
    traegt_nicht = bool(z["traegt_nicht"])

    termin = ablage.eine(
        "SELECT * FROM termin WHERE objekt_id = ? ORDER BY datum LIMIT 1", objekt_id
    )
    aufgaben = ablage.alle(
        "SELECT * FROM aufgabe WHERE objekt_id = ? AND status = 'offen'"
        " ORDER BY faellig", objekt_id
    )

    # Fliesstexte vom Modell - gespeist ausschliesslich aus Feldern und
    # woertlichen Zitaten. Ohne Modell bleibt das Dossier bei den Tatsachen.
    texte = fliesstext(
        k, modell,
        felder=_felder_fuer_das_modell(z, quellen, kaskade, fehlend),
        zitate={name: wert for name, wert in (
            ("Gutachtenzitat", z["gutachtenzitat"]),
            ("Zustandstext", z["zustandstext"]),
        ) if wert},
    )

    teile: list[str] = []
    t = teile.append

    t(f"# Terminsdossier {z['aktenzeichen']}")
    t("")
    t(f"**{z['ort'] or 'Ort unbekannt'}"
      f"{', ' + z['strasse'] if z['strasse'] else ''}** · {z['land']}  ")
    t(f"Erstellt am {date.today().isoformat()} · Regelstand {z['regelstand_id'] or '—'} "
      f"· Bewertung vom {z['datum'] or '—'}")
    t("")
    t("> **Kein Gebot ohne Akteneinsicht.** Diese Anwendung rechnet und sammelt. "
      "Sie entscheidet nichts.")
    t("")

    # ---- 0  Entscheidungsblatt --------------------------------------------
    t("## 0 · Entscheidungsblatt")
    t("")
    if traegt_nicht:
        t("### Höchstgebot")
        t("")
        t("|                     |                                        |")
        t("|---------------------|----------------------------------------|")
        t("| **Höchstgebot**     |                                        |")
        t("")
        t("> **Dieses Feld bleibt bewusst leer.** Hausgeld und Ist-Miete sind nicht")
        t("> belegt. Ohne beide trägt keine Höchstgebotszahl. Nach der Akteneinsicht")
        t("> von Hand eintragen.")
        t(">")
        if z["hoechstgebot"] is None and z["verkehrswert"]:
            t("> Die reine Kassenrechnung ergibt hier **gar kein mögliches Gebot**:")
            t("> Sanierungspuffer und Hausgeldvorrecht übersteigen zusammen schon die")
            t("> Kassengrenze.")
        else:
            t("> Zur Orientierung, **nicht als Gebotsgrenze**: die reine Kassenrechnung")
            t(f"> ergäbe {_euro(z['hoechstgebot'])} (bindend: {z['bindende_grenze'] or '—'}).")
    else:
        t("| Größe | Betrag |")
        t("|---|---:|")
        t(f"| **Höchstgebot** | **{_euro(z['hoechstgebot'])}** |")
        t(f"| Bindende Grenze | {z['bindende_grenze'] or '—'} |")
        t(f"| Ungestuft | {_euro(z['hoechstgebot_roh'])} |")
    t("")
    t("### Abbruchgrenzen")
    t("")
    t("| Größe | Betrag |")
    t("|---|---:|")
    t(f"| Gesetzliches Mindestgebot (5/10, § 85a ZVG) | {_euro(z['mindestgebot_5_10'])} |")
    t(f"| 7/10-Grenze (§ 74a ZVG) | {_euro(z['grenze_7_10'])} |")
    t(f"| Sicherheitsleistung (§ 68 ZVG, "
      f"{_prozent(k('zvg.sicherheitsleistung_anteil'), 0)}) | {_euro(z['sicherheitsleistung'])} |")
    t(f"| Kassengrenze | {_euro(k.kassengrenze)} |")
    t("")
    if z["hoechstgebot"] is not None and z["mindestgebot_5_10"] is not None \
            and z["hoechstgebot"] < z["mindestgebot_5_10"]:
        luecke = z["mindestgebot_5_10"] - z["hoechstgebot"]
        t(f"> **Im ersten Termin gibt es kein zulässiges Gebot.** Das Höchstgebot liegt")
        t(f"> {_euro(luecke)} unter der 5/10-Grenze. Ein Gebot darunter ist nach § 85a ZVG")
        t("> nicht zuschlagsfähig. Erst der zweite Termin kommt in Betracht.")
        t("")
    t("### Im Saal mitzuschreiben")
    t("")
    for zeile in (
        "Verfahrensart: erster oder zweiter Termin",
        "Geringstes Gebot und bestehenbleibende Rechte (§ 44 ZVG)",
        "Angaben des Rechtspflegers zu Abteilung II",
        "Nennung von Hausgeldrückständen (§ 10 I Nr. 2 ZVG)",
        "Höchstes abgegebenes Gebot und Bietername",
        "Anträge auf Versagung des Zuschlags",
    ):
        t(f"- [ ] {zeile}")
    t("")

    # ---- 1  Verfahren und Termin ------------------------------------------
    t("## 1 · Verfahren und Termin")
    t("")
    t("| Angabe | Wert |")
    t("|---|---|")
    t(f"| Aktenzeichen | {z['aktenzeichen']} |")
    t(f"| Gericht | {z['gericht'] or '—'} |")
    t(f"| Termin | {(termin['datum'] if termin else None) or '—'} "
      f"{(termin['uhrzeit'] if termin else '') or ''} |")
    t(f"| Saal | {(termin['saal'] if termin else None) or '—'} |")
    t(f"| Verfahrensart | {(termin['art'] if termin else None) or 'unbekannt — beim Gericht erfragen'} |")
    t(f"| Ausgebot | {_euro(z['verkehrswert'])} (Verkehrswert) |")
    t(f"| Termin bestätigt am | {(termin['bestaetigt_am'] if termin else None) or '— noch nicht bestätigt'} |")
    t("")
    if z["aufgehoben"]:
        t("> **Achtung: Dieser Termin ist als aufgehoben markiert.** Vor jeder Fahrt")
        t("> beim Gericht gegenprüfen. Auf einer einzigen Seite Sachsen-Anhalt waren")
        t("> sechs Termine aufgehoben.")
        t("")

    # ---- 2  Objekt, jedes Feld mit Quelle ---------------------------------
    t("## 2 · Objekt")
    t("")
    t("Jede Zahl trägt ihre Quelle. Ein Gedankenstrich heißt *nicht bekannt*, nie *null*.")
    t("")
    t("| Feld | Wert | Quelle |")
    t("|---|---:|---|")
    for feld, beschriftung, formatierer in (
        ("verkehrswert", "Verkehrswert", lambda v: _euro(v)),
        ("flaeche", "Wohnfläche", lambda v: _zahl(v, 2, "m²")),
        ("objektart", "Objektart", str),
        ("wohnungseigentum", "Wohnungseigentum", _ja_nein),
        ("mea", "Miteigentumsanteil", str),
        ("baujahr", "Baujahr", str),
        ("sanierungsjahr", "Letzte Sanierung", str),
        ("denkmal", "Denkmalschutz", _ja_nein),
        ("innenbesichtigung", "Innenbesichtigung erfolgt", _ja_nein),
        # Getrennt gefuehrt: das ist die Angabe der Trefferliste, nicht die
        # Tatsache. Sie geht in KEINE Rechnung ein.
        ("besichtigung_quelle", "Besichtigung laut Trefferliste", _ja_nein),
        ("vermietet", "Vermietet", _ja_nein),
        ("energieklasse", "Energieeffizienzklasse", str),
        ("ist_miete", "Ist-Miete (Jahr, kalt)", lambda v: _euro(v)),
        ("hausgeld", "Hausgeld (Monat)", lambda v: _euro(v, 2)),
        ("bog_instandsetzung", "boG Instandsetzung", lambda v: _euro(v)),
        ("vervielfaeltiger", "Rohertragsvervielfältiger", lambda v: _zahl(v, 2)),
        ("abt_ii", "Abteilung II", str),
        ("einwohner", "Einwohner der Gemeinde", lambda v: _zahl(v, 0)),
    ):
        wert = z[feld] if feld in z.keys() else None
        anzeige = formatierer(wert) if wert is not None else "—"
        t(f"| {beschriftung} | {anzeige} | {_quelle(quellen, feld)} |")
    t("")

    # ---- 3  Belegstatus ----------------------------------------------------
    t("## 3 · Belegstatus")
    t("")
    if fehlend:
        t("Was fehlt — und was es kostet, wenn es schlecht ausfällt:")
        t("")
        t("| Offene Tatsache | Folge bei ungünstigem Ausgang |")
        t("|---|---|")
        for eintrag in fehlend:
            t(f"| {eintrag} | {_folge(eintrag)} |")
    else:
        t("Alle für das Regelwerk erforderlichen Tatsachen liegen belegt vor.")
    t("")

    # ---- 4  Rechenkern -----------------------------------------------------
    t("## 4 · Rechenkern")
    t("")
    t("| Größe | Wert | Herleitung |")
    t("|---|---:|---|")
    t(f"| Sanierungspuffer | {_euro(z['sanierungspuffer'])} | {z['sanierungspuffer_quelle'] or ''} |")
    t(f"| Hausgeldvorrecht | {_euro(_hausgeldvorrecht(k, z))} | "
      f"{_prozent(k('gik.hausgeldvorrecht_anteil'), 0)} des Verkehrswerts, § 10 I Nr. 2 ZVG |")
    t(f"| Gesamtinvestition am gesetzlichen Boden | {_euro(z['gik'])} | "
      f"Gebot × (1 + Nebenkosten) + Sanierung + Hausgeldvorrecht |")
    t(f"| Jahreskaltmiete | {_euro(z['jahreskaltmiete'])} | |")
    t(f"| Bewirtschaftungsquote b | {_prozent(z['b'])} | "
      f"{'gerechnet' if z['b_gerechnet'] is not None else 'Pauschale'} |")
    if z["b_gerechnet"] is not None:
        t(f"| b, gerechnet | {_prozent(z['b_gerechnet'])} | "
          f"(Hausgeld × 12 × {k('bewirtschaftung.anteil_nicht_umlagefaehig')} + "
          f"{_euro(k('bewirtschaftung.verwaltung_fest'))} + "
          f"{k('bewirtschaftung.ruecklage_anteil')} × Jahresmiete) ÷ Jahresmiete |")
    t(f"| Rendite am gesetzlichen Boden | {_prozent(z['rendite'], 2)} | "
      f"Ziel {_prozent(k('rendite.ziel'), 1)} |")
    t(f"| Bodenmiete (B.9a) | {_zahl(z['bodenmiete'], 2, '€/m²')} | |")
    t(f"| Verkehrswert-Obergrenze (B.9b) | {_euro(z['vw_obergrenze'])} | "
      f"(Kasse − Sanierung) ÷ {k('boden.faktor_boden')} |")
    t("")
    t("### Gebotsstaffel")
    t("")
    t(_staffel(k, z))
    t("")

    # ---- 5  Höchstgebot ----------------------------------------------------
    t("## 5 · Höchstgebot — welche Grenze bindet")
    t("")
    if traegt_nicht:
        t("**Keine.** Ohne belegtes Hausgeld und ohne belegte Ist-Miete lässt sich")
        t("die Renditegrenze nicht rechnen. Was bleibt, ist die Kassenrechnung — und")
        t("die ist eine Obergrenze der Zahlungsfähigkeit, keine Gebotsempfehlung.")
    else:
        t(f"Bindend ist die **{z['bindende_grenze']}**.")
        t("")
        t("- **Kasse**: das Eigenkapital abzüglich Mindestreserve begrenzt die")
        t("  Gesamtinvestition.")
        t("- **Rendite**: die Zielrendite begrenzt den Kaufpreis, bevor die Kasse es tut.")
    t("")
    if texte.einordnung:
        t("### Einordnung")
        t("")
        for aussage, beleg in texte.einordnung:
            t(f"- {aussage}  ")
            t(f"  <sub>Beleg: {beleg}</sub>")
        t("")

    # ---- 6  K.-o.-Prüfung --------------------------------------------------
    t("## 6 · K.-o.-Prüfung")
    t("")
    t("| | Regel | Ergebnis | Begründung |")
    t("|---|---|---|---|")
    for befund in kaskade:
        if not isinstance(befund, dict):
            continue
        ergebnis = str(befund.get("ergebnis") or "?")
        zeichen = {"erfuellt": "✓", "verletzt": "✗", "offen": "?", "warnung": "!",
                   "n/a": "–"}.get(ergebnis, "?")
        zusatz = " _(Warnflagge)_" if befund.get("modus") == "warnung" else ""
        begruendung = str(befund.get("begruendung") or "").replace("|", "\\|")
        t(f"| {zeichen} | {befund.get('regel', '?')} | {ergebnis}{zusatz} "
          f"| {begruendung} |")
    t("")
    t("Ein Fragezeichen ist **kein Nein**. Eine fehlende Angabe führt nie zur")
    t("Ablehnung, sondern in die Handprüfung.")
    t("")

    # ---- 7  Rechtsrahmen ---------------------------------------------------
    t("## 7 · Rechtsrahmen")
    t("")
    t(f"- **§ 85a ZVG** — Im **ersten** Termin ist kein Gebot unter 5/10 des")
    t(f"  Verkehrswerts zuschlagsfähig. Hier: {_euro(z['mindestgebot_5_10'])}.")
    t(f"- **§ 74a ZVG** — Unter 7/10 kann ein nicht gedeckter Berechtigter die")
    t(f"  Versagung des Zuschlags beantragen. Hier: {_euro(z['grenze_7_10'])}.")
    t("- **§ 63 ZVG** — Einzel-, Gruppen- und Gesamtausgebot. Bei mehreren")
    t("  Grundstücken auf die Ausgebotsart achten.")
    t(f"- **§ 68 ZVG** — Sicherheitsleistung auf Verlangen eines Beteiligten, "
      f"{_prozent(k('zvg.sicherheitsleistung_anteil'), 0)} des Verkehrswerts = "
      f"{_euro(z['sicherheitsleistung'])}. **Unbar** — Bargeld und Schecks werden nicht")
    t("  angenommen. Die Überweisung muss vor dem Termin gutgeschrieben sein.")
    t(f"- **§ 10 I Nr. 2 ZVG** — Hausgeldvorrecht der WEG, bis zu "
      f"{_prozent(k('gik.hausgeldvorrecht_anteil'), 0)} des Verkehrswerts, im Rang **vor**")
    t("  den Grundpfandrechten. Fällt auf den Ersteher zusätzlich zum Gebot.")
    t("- **§ 49 ZVG** — Fälligkeit des Bargebots; Verzinsung ab dem Zuschlag.")
    t("")

    # ---- 8  Vor dem Termin -------------------------------------------------
    t("## 8 · Vor dem Termin")
    t("")
    if aufgaben:
        t("| Fällig | Aufgabe |")
        t("|---|---|")
        for aufgabe in aufgaben:
            t(f"| {aufgabe['faellig'] or '—'} | {aufgabe['titel']} |")
    else:
        t("_Keine offenen Aufgaben erfasst._")
    t("")
    for zeile in (
        "Verkehrswertgutachten beim Amtsgericht einsehen (Hausgeld, Abteilung II, Rücklage)",
        "WEG-Protokolle der letzten drei Jahre beim Verwalter anfordern",
        "Grundbuchauszug prüfen, insbesondere Abteilung II",
        "Sicherheitsleistung unbar veranlassen",
        "Termin telefonisch bestätigen lassen",
        "Anfahrt und Ausweis",
    ):
        t(f"- [ ] {zeile}")
    t("")

    # ---- 9  Im Termin ------------------------------------------------------
    t("## 9 · Im Termin")
    t("")
    t("1. **Bekanntmachungsteil** — Der Rechtspfleger verliest das geringste Gebot")
    t("   und die bestehenbleibenden Rechte. Mitschreiben.")
    t("2. **Bietstunde** — mindestens 30 Minuten (§ 73 ZVG).")
    t("3. **Verhandlung über den Zuschlag.**")
    t("")
    t("### Die Rechnung im Saal")
    t("")
    t("```")
    t("  Gebot                              ______________ €")
    nk_satz = _nk_satz(k, z)
    t(f"+ Nebenkosten ({nk_satz})                ______________ €")
    t(f"+ Sanierung ({_euro(z['sanierungspuffer'])})            ______________ €")
    t(f"+ Hausgeldvorrecht ({_euro(_hausgeldvorrecht(k, z))})   ______________ €")
    t("  ------------------------------------------------")
    t("= Gesamtinvestition                  ______________ €")
    t(f"  Kassengrenze                       {_euro(k.kassengrenze):>14}")
    t("```")
    t("")

    # ---- 10  Nach dem Zuschlag --------------------------------------------
    t("## 10 · Nach dem Zuschlag")
    t("")
    t("- Das Eigentum geht **mit der Verkündung** des Zuschlagsbeschlusses über.")
    t("- Das Bargebot ist im Verteilungstermin fällig und ab dem Zuschlag zu")
    t("  verzinsen (§ 49 ZVG).")
    t("- Grunderwerbsteuer wird nach dem Meistgebot bemessen.")
    t("- Ertragsrechnung nach dem ersten vollen Jahr gegen die hier gerechnete")
    t("  Rendite stellen — **ist die Rendite eingetreten, die vor dem Gebot")
    t("  gerechnet wurde?**")
    t("")

    # ---- 11  Risiken -------------------------------------------------------
    t("## 11 · Risiken")
    t("")
    if warnungen:
        t("### Aus der Rechnung")
        t("")
        for warnung in warnungen:
            t(f"- {warnung}")
        t("")
    if texte.risiken:
        t("### Aus den Unterlagen")
        t("")
        t("Jede Aussage ist auf ein Feld oder ein wörtliches Zitat zurückgeführt.")
        t("")
        for aussage, beleg in texte.risiken:
            t(f"- {aussage}  ")
            t(f"  <sub>Beleg: {beleg}</sub>")
        t("")
    for hinweis in texte.hinweise:
        t(f"> _{hinweis}_")
        t("")
    if z["zustandstext"] or z["gutachtenzitat"]:
        t("")
        t("### Wörtlich aus dem Gutachten")
        t("")
        for text in (z["gutachtenzitat"], z["zustandstext"]):
            if text:
                t(f"> {str(text)[:1500]}")
                t("")
    if not warnungen and not texte.risiken and not z["zustandstext"]:
        t("_Keine Risiken erfasst. Das heißt nicht, dass keine bestehen —")
        t("es heißt, dass das Gutachten noch nicht gelesen wurde._")
    t("")

    # ---- 12  Abbruchkriterien ---------------------------------------------
    t("## 12 · Abbruchkriterien")
    t("")
    t("Trifft eines davon zu, wird **nicht** geboten:")
    t("")
    for zeile in (
        "Das Gutachten war nicht einzusehen.",
        "Hausgeldrückstände sind nicht beziffert.",
        "Abteilung II enthält ein Recht, das bestehen bleibt "
        "(Wohnrecht, Nießbrauch, Reallast).",
        "Die WEG-Protokolle nennen eine beschlossene, nicht angesparte Sonderumlage.",
        "Die Instandhaltungsrücklage ist nicht beziffert oder aufgezehrt.",
        "Die Wohnung ist nicht in sich abgeschlossen.",
        f"Die Gesamtinvestition übersteigt {_euro(k.kassengrenze)}.",
        "Die Bietstunde treibt das Gebot über das eingetragene Höchstgebot.",
    ):
        t(f"- [ ] {zeile}")
    t("")

    # ---- Quellen -----------------------------------------------------------
    t("## Quellen")
    t("")
    t(f"- Trefferliste: {z['url'] or '—'}")
    pdfs = json.loads(z["pdf_links"] or "[]") if z["pdf_links"] else []
    for verweis in pdfs:
        t(f"- Dokument: {verweis}")
    t(f"- Regelstand: Nr. {z['regelstand_id'] or '—'}, Prüfsumme "
      f"`{k.datei_hash[:16]}`")
    t(f"- Erzeugt von zvgsweep am {date.today().isoformat()}")
    t("")
    t(HAFTUNG)

    return "\n".join(teile)


# ---------------------------------------------------------------------------
#  Fliesstexte vom Sprachmodell (Paragraph 10)
#
#  Gespeist ausschliesslich aus Datenbankfeldern und woertlichen
#  Gutachtenzitaten. NICHTS hinzuerfinden - jede Aussage muss auf ein Feld
#  oder ein Zitat zurueckfuehrbar sein. Was sich nicht zurueckfuehren
#  laesst, wird verworfen, nicht abgeschwaecht.
# ---------------------------------------------------------------------------

SYSTEM_FLIESSTEXT = """Du formulierst Risikohinweise und Einordnungen fuer das \
Terminsdossier einer Zwangsversteigerung.

Diese Regeln sind bindend:

1. ERFINDE NICHTS. Du darfst ausschliesslich das verwenden, was dir unten
   als Feld oder als woertliches Zitat gegeben wird. Kein Allgemeinwissen
   ueber Immobilien, keine Marktlage, keine Erfahrungswerte, keine
   Vermutungen ueber das, was ueblicherweise der Fall ist.
2. JEDE AUSSAGE BRAUCHT EINEN BELEG. Zu jeder Aussage gibst du an, worauf
   sie sich stuetzt: entweder den Namen eines der gegebenen Felder
   (beleg_art "feld") oder ein WOERTLICHES, unveraendertes Zitat aus dem
   gegebenen Gutachtentext (beleg_art "zitat"). Eine Aussage ohne
   ueberpruefbaren Beleg wird verworfen.
3. EINE FEHLENDE ANGABE IST EIN RISIKO, KEIN MANGEL DES OBJEKTS. Steht ein
   Feld auf null, sag was es bedeutet, dass es fehlt - nicht, wie es
   vermutlich aussieht.
4. KEINE EMPFEHLUNG. Schreibe nicht, ob geboten werden soll, ob der Preis
   guenstig ist oder ob sich das lohnt. Diese Anwendung entscheidet nichts.
5. Schreibe auf Deutsch, sachlich, in ganzen Saetzen. Ein bis zwei Saetze je
   Aussage."""

SCHEMA_FLIESSTEXT: dict[str, Any] = {
    "type": "object",
    "properties": {
        abschnitt: {
            "type": "array",
            "description": beschreibung,
            "items": {
                "type": "object",
                "properties": {
                    "aussage": {"type": "string"},
                    "beleg_art": {"type": "string", "enum": ["feld", "zitat"]},
                    "beleg": {
                        "type": "string",
                        "description": "Feldname aus der Liste ODER woertliches "
                                       "Zitat aus dem Gutachtentext.",
                    },
                },
                "required": ["aussage", "beleg_art", "beleg"],
                "additionalProperties": False,
            },
        }
        for abschnitt, beschreibung in (
            ("risiken", "Was an diesem Objekt schiefgehen kann, hoechstens acht Punkte."),
            ("einordnung", "Was die gerechneten Zahlen bedeuten, hoechstens vier Punkte. "
                           "Keine Empfehlung."),
        )
    },
    "required": ["risiken", "einordnung"],
    "additionalProperties": False,
}


@dataclass
class Fliesstext:
    """Vom Modell erzeugte Aussagen samt ihrer Belege."""

    risiken: list[tuple[str, str]] = field(default_factory=list)
    einordnung: list[tuple[str, str]] = field(default_factory=list)
    verworfen: list[str] = field(default_factory=list)
    hinweise: list[str] = field(default_factory=list)

    @property
    def leer(self) -> bool:
        return not self.risiken and not self.einordnung


def fliesstext(
    k: Konfig, modell: Any, *, felder: dict[str, Any], zitate: dict[str, str]
) -> Fliesstext:
    """Holt Risiken und Einordnung vom Modell und prueft jeden Beleg.

    Nicht belegte Aussagen werden verworfen. Ist kein Modell verfuegbar,
    kommt ein leeres Ergebnis zurueck - das Dossier bleibt dann bei den
    belegten Tatsachen.
    """
    from gutachten import _zitat_gefunden
    from llm import LLMFehler, text_block

    ergebnis = Fliesstext()
    if modell is None or not modell.verfuegbar:
        grund = modell.grund_der_nichtverfuegbarkeit() if modell else \
            "Kein Sprachmodell uebergeben."
        ergebnis.hinweise.append(f"Keine Fliesstexte erzeugt: {grund}")
        return ergebnis

    feldliste = "\n".join(
        f"  {name} = {'null' if wert is None else wert!r}" for name, wert in felder.items()
    )
    zitatliste = "\n\n".join(f"[{name}]\n{text}" for name, text in zitate.items() if text)

    inhalt = [text_block(
        "Gegebene Felder (mehr gibt es nicht):\n"
        f"{feldliste}\n\n"
        "Woertlicher Gutachtentext:\n"
        f"{zitatliste or '(kein Gutachtentext vorhanden)'}\n\n"
        "Formuliere daraus Risiken und Einordnung. Was hier nicht steht, "
        "gibt es fuer dich nicht."
    )]

    try:
        antwort = modell.frage_struktur(
            system=SYSTEM_FLIESSTEXT, inhalt=inhalt, schema=SCHEMA_FLIESSTEXT,
            aufwand=str(k("llm.aufwand_fliesstext")),
        )
    except LLMFehler as fehler:
        ergebnis.hinweise.append(f"Modellaufruf gescheitert: {fehler}")
        return ergebnis

    ergebnis.hinweise.extend(antwort.hinweise)
    if not antwort.daten:
        ergebnis.hinweise.append("Das Modell hat keine verwertbare Antwort geliefert.")
        return ergebnis

    schwelle = float(k("gutachten.zitat_mindestaehnlichkeit", 0.90))
    gesamttext = "\n".join(zitate.values())

    for abschnitt in ("risiken", "einordnung"):
        for eintrag in antwort.daten.get(abschnitt) or []:
            if not isinstance(eintrag, dict):
                continue
            aussage = str(eintrag.get("aussage") or "").strip()
            art = str(eintrag.get("beleg_art") or "")
            beleg = str(eintrag.get("beleg") or "").strip()
            if not aussage or not beleg:
                ergebnis.verworfen.append(f"Aussage ohne Beleg: {aussage[:70]!r}")
                continue

            if art == "feld":
                if beleg not in felder:
                    ergebnis.verworfen.append(
                        f"Beleg nennt ein Feld, das es nicht gibt ({beleg!r}): {aussage[:60]!r}"
                    )
                    continue
                belegtext = f"Feld {beleg}"
            else:
                if not _zitat_gefunden(beleg, gesamttext, schwelle):
                    ergebnis.verworfen.append(
                        f"Zitat im Gutachtentext nicht auffindbar ({beleg[:60]!r})"
                    )
                    continue
                belegtext = f"\u201e{beleg.strip()}\u201c"

            getattr(ergebnis, abschnitt).append((aussage, belegtext))

    if ergebnis.verworfen:
        ergebnis.hinweise.append(
            f"{len(ergebnis.verworfen)} Aussage(n) verworfen, weil der Beleg nicht traegt."
        )
    return ergebnis


def _felder_fuer_das_modell(z: Any, quellen: dict[str, str],
                            kaskade: list[dict[str, Any]],
                            fehlend: list[str]) -> dict[str, Any]:
    """Die Felder, die das Modell verwenden darf - und sonst nichts.

    Fehlende Werte werden ausdruecklich als None mitgegeben, damit das
    Modell ueber die Luecke schreiben kann statt sie zu fuellen.
    """
    felder: dict[str, Any] = {}
    for feld in ("aktenzeichen", "land", "ort", "objektart", "verkehrswert", "flaeche",
                 "wohnungseigentum", "mea", "baujahr", "sanierungsjahr", "denkmal",
                 "innenbesichtigung", "vermietet", "leerstand", "abgeschlossen",
                 "energieklasse", "ist_miete", "hausgeld", "bog_instandsetzung",
                 "vervielfaeltiger", "abt_ii", "einwohner", "aufgehoben",
                 "status", "hoechstgebot", "bindende_grenze", "gik", "rendite", "b",
                 "sanierungspuffer", "mindestgebot_5_10", "jahreskaltmiete",
                 "bodenmiete", "vw_obergrenze"):
        try:
            felder[feld] = z[feld]
        except (KeyError, IndexError):
            continue
    felder["quelle_je_feld"] = quellen
    felder["offene_tatsachen"] = fehlend
    felder["regelbefunde"] = [
        f"{b.get('regel', '?')}: {b.get('ergebnis', '?')} - {b.get('begruendung', '')}"
        for b in kaskade if isinstance(b, dict)
    ]
    return felder


def _wohnungseigentum(z: Any) -> bool | None:
    """Dieselbe Herleitung wie in der Rangliste - sonst stuenden hier andere
    Zahlen als dort. Aus dem Feld, sonst aus der Objektart."""
    from regeln import wohnungseigentum_aus

    return wohnungseigentum_aus(z["wohnungseigentum"], z["objektart"])


def _hausgeldvorrecht(k: Konfig, z: Any) -> float | None:
    if z["verkehrswert"] is None:
        return None
    if _wohnungseigentum(z):
        return float(k("gik.hausgeldvorrecht_anteil")) * float(z["verkehrswert"])
    return 0.0


def _nk_satz(k: Konfig, z: Any) -> str:
    try:
        satz, belegt = k.nebenkostensatz(z["land"], z["hoechstgebot"] or 0.0)
    except Exception:      # noqa: BLE001
        return "—"
    return f"{satz * 100:.1f} %".replace(".", ",") + ("" if belegt else ", NICHT belegt")


def _staffel(k: Konfig, z: Any) -> str:
    """Gebotsstaffel: Gebotshoehen gegen Mietansaetze.

    Zwei Tabellen. Die erste zeigt je Gebot die Gesamtinvestition und ob sie
    in die Kasse passt - das ist die harte Grenze. Die zweite spannt die
    Gebote gegen Mietansaetze und zeigt die Rendite in jeder Kombination.

    Die zweite Tabelle BEHAUPTET NICHTS ueber die Miete dieses Objekts. Sie
    sagt, was bei welcher Miete herauskaeme. Ist eine Miete belegt, wird ihre
    Spalte gekennzeichnet.
    """
    from regeln import gesamtinvestition, rendite

    vw = z["verkehrswert"]
    if not vw:
        return "_Ohne Verkehrswert nicht berechenbar._"

    puffer = float(z["sanierungspuffer"] or 0)
    we = bool(_wohnungseigentum(z))
    b = float(z["b"] or k("bewirtschaftung.pauschale"))
    flaeche = z["flaeche"]

    gebote = sorted({
        round(float(vw) * float(anteil)) for anteil in k("dossier.gebotsanteile")
    } | ({round(float(z["hoechstgebot"]))} if z["hoechstgebot"] else set()))
    gebote = [g for g in gebote if g > 0]

    # --- Tabelle 1: passt das Gebot in die Kasse? --------------------------
    zeilen = ["| Gebot | Anteil VW | Nebenkosten | Gesamtinvestition | in der Kasse |",
              "|---:|---:|---:|---:|:---:|"]
    for gebot in gebote:
        gik, satz, _ = gesamtinvestition(
            k, gebot=float(gebot), land=z["land"], verkehrswert=float(vw),
            puffer=puffer, wohnungseigentum=we,
        )
        marke = "ja" if gik <= k.kassengrenze else "**nein**"
        if z["hoechstgebot"] and gebot == round(float(z["hoechstgebot"])):
            marke += " ←"
        zeilen.append(
            f"| {_euro(gebot)} | {gebot / float(vw) * 100:.0f} % | "
            f"{satz * 100:.1f} % | {_euro(gik)} | {marke} |"
        )

    if not flaeche:
        zeilen.append("")
        zeilen.append("_Ohne Wohnfläche keine Renditestaffel: der Mietansatz je m² "
                      "lässt sich nicht auf eine Jahresmiete umrechnen._")
        return "\n".join(zeilen)

    # --- Tabelle 2: Gebot gegen Mietansatz ---------------------------------
    ansaetze = [float(x) for x in k("dossier.mietansaetze")]
    belegte_qm: float | None = None
    if z["jahreskaltmiete"] and flaeche:
        belegte_qm = float(z["jahreskaltmiete"]) / 12 / float(flaeche)
        if not any(abs(belegte_qm - a) < 0.005 for a in ansaetze):
            ansaetze = sorted(ansaetze + [round(belegte_qm, 2)])

    kopf = "| Gebot |" + "".join(
        f" {_zahl(a, 2)}{' •' if belegte_qm is not None and abs(a - belegte_qm) < 0.005 else ''} |"
        for a in ansaetze
    )
    zeilen += ["", "**Rendite je Gebot und Mietansatz** (€/m² und Monat):", "",
               kopf, "|---:|" + "---:|" * len(ansaetze)]

    ziel = float(k("rendite.ziel"))
    for gebot in gebote:
        gik, _, _ = gesamtinvestition(
            k, gebot=float(gebot), land=z["land"], verkehrswert=float(vw),
            puffer=puffer, wohnungseigentum=we,
        )
        felder = []
        for ansatz in ansaetze:
            wert = rendite(k, jahreskaltmiete=ansatz * float(flaeche) * 12, gik=gik, b=b)
            text = _prozent(wert, 1)
            if wert is not None and wert >= ziel:
                text = f"**{text}**"
            felder.append(f" {text} |")
        zeilen.append(f"| {_euro(gebot)} |" + "".join(felder))

    zeilen += [
        "",
        f"Fett: Zielrendite von {_prozent(ziel, 1)} erreicht. "
        + ("Der Punkt kennzeichnet den **belegten** Mietansatz."
           if belegte_qm is not None
           else "**Kein Mietansatz ist belegt** – die Tabelle sagt, was bei welcher "
                "Miete herauskäme, nicht was diese Wohnung einbringt."),
    ]
    return "\n".join(zeilen)


#: Was es kostet, wenn eine offene Tatsache schlecht ausfaellt.
_FOLGEN: tuple[tuple[str, str], ...] = (
    ("Hausgeld", "Ein Hausgeld über der Erwartung senkt die Rendite unmittelbar und kann "
                 "B.1 reißen lassen. Rückstände des Voreigentümers fallen bis zu 5 % des "
                 "Verkehrswerts zusätzlich an (§ 10 I Nr. 2 ZVG)."),
    ("Ist-Miete", "Ohne belegte Miete gibt es keine Rendite und damit keine Renditegrenze. "
                  "Das Höchstgebot beruht dann allein auf der Kasse."),
    ("WEG-Protokolle", "Eine beschlossene, nicht angesparte Sonderumlage trifft den Ersteher "
                       "in voller Höhe. Das ist der häufigste Grund, ein Gebot abzusagen."),
    ("Rücklage", "Eine aufgezehrte Instandhaltungsrücklage bedeutet Sonderumlagen."),
    ("Abgeschlossenheit", "Ohne Abgeschlossenheit ist kein Wohnungseigentum entstanden. "
                          "K.-o. nach B.8."),
    ("Energieklasse", "Klasse F oder schlechter reißt B.5 und kündigt Sanierungspflichten an."),
    ("Einwohnerzahl", "Unter 15.000 Einwohnern reißt B.6 — Vermietbarkeit und Wiederverkauf."),
    ("Marktuntergrenze", "Ohne belegte Marktmiete bleibt B.9a ungeprüft. Es wird nicht geschätzt."),
    ("Innenbesichtigung", "Ohne Innenbesichtigung verdoppelt sich der Sanierungspuffer."),
    ("Denkmalschutz", "Denkmalschutz erhöht den Sanierungspuffer um ein Viertel und bindet "
                      "jede Maßnahme an die Behörde."),
    ("Vermietungsstand", "Leerstand halbiert den Mietansatz (B.7)."),
    ("Verkehrswert", "Ohne Verkehrswert ist weder das gesetzliche Mindestgebot noch die "
                     "Gesamtinvestition berechenbar."),
    ("Wohnflaeche", "Ohne Fläche keine Bodenmiete und damit keine B.9a-Prüfung."),
    ("Abteilung II", "Ein bestehenbleibendes Recht (Wohnrecht, Nießbrauch) kann das Objekt "
                     "wertlos machen."),
    ("Objektart", "'Sonstiges' ist als Objektart wertlos. In Greiz steckte dahinter ein Wohnhaus."),
)


def _folge(eintrag: str) -> str:
    for stichwort, folge in _FOLGEN:
        if stichwort.lower() in eintrag.lower():
            return folge
    return "Ohne diese Angabe bleibt die Prüfung unvollständig."


# ---------------------------------------------------------------------------
#  Ablegen
# ---------------------------------------------------------------------------


def dateiname(aktenzeichen: str, ort: str | None) -> str:
    """Ein Dateiname, der sich im Dateimanager wiederfinden laesst."""
    roh = f"{aktenzeichen} {ort or ''}".strip()
    roh = (roh.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
              .replace("Ä", "Ae").replace("Ö", "Oe").replace("Ü", "Ue")
              .replace("ß", "ss"))
    roh = re.sub(r"[^A-Za-z0-9]+", "-", roh).strip("-")
    return f"{roh or 'dossier'}.md"


def schreibe(k: Konfig, ablage: Ablage, objekt_id: int, modell: Any = None,
             ziel: str | Path | None = None) -> Path:
    """Erzeugt das Dossier und legt es unter /share/zvg ab.

    Der Pfad wird in der Tabelle dokument vermerkt, mit Pruefsumme - so ist
    spaeter nachvollziehbar, welche Fassung ausgedruckt wurde.
    """
    z = _lade(ablage, objekt_id)
    if z is None:
        raise ValueError(f"Kein Objekt mit der Nummer {objekt_id}.")

    text = erzeuge(k, ablage, objekt_id, modell)

    ordner = Path(ziel) if ziel else (
        Path(str(k("ablage.berichte"))) / str(k("dossier.unterverzeichnis", "dossiers"))
    )
    ordner.mkdir(parents=True, exist_ok=True)
    pfad = ordner / dateiname(z["aktenzeichen"], z["ort"])
    pfad.write_text(text, encoding="utf-8")

    ablage.dokument_sichern(
        pfad=str(pfad), art="dossier", objekt_id=objekt_id,
        quelle="zvgsweep", sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )
    log.info("Dossier geschrieben: %s", pfad)
    return pfad


# ---------------------------------------------------------------------------
#  Kontext-Ausgabe (Paragraph 12)
# ---------------------------------------------------------------------------


def kontext(k: Konfig, ablage: Ablage, objekt_id: int | None = None) -> str:
    """Markdown-Paket zum Objekt oder zum Gesamtstand.

    Die Anwendung haelt Fakten und rechnet; das Abwaegen passiert im
    Gespraech, und dieser Export ist die Bruecke dorthin.
    """
    teile: list[str] = []
    t = teile.append

    t(f"# Kontext-Ausgabe · {date.today().isoformat()}")
    t("")
    t(f"Regelstand: Prüfsumme `{k.datei_hash}`, Kassengrenze {_euro(k.kassengrenze)}.")
    t("")

    if objekt_id is None:
        t("## Gesamtstand")
        t("")
        for status in ("treffer", "beobachten", "unvollstaendig", "abgelehnt"):
            anzahl = ablage.wert(
                "SELECT count(*) FROM bewertung b WHERE b.status = ?"
                " AND b.id = (SELECT max(id) FROM bewertung WHERE objekt_id = b.objekt_id)",
                status,
            ) or 0
            t(f"- **{status}**: {anzahl}")
        t("")
        lauf = ablage.letzter_lauf()
        if lauf:
            t(f"Letzter Lauf {lauf['beginn']}, Status {lauf['status']}, "
              f"{lauf['gesichtet']} Objekte gesichtet.")
        t("")
        t(HAFTUNG)
        return "\n".join(teile)

    z = _lade(ablage, objekt_id)
    if z is None:
        return "# Nicht gefunden\n"

    quellen = json.loads(z["quelle_je_feld"] or "{}")
    kaskade = json.loads(z["kaskade"] or "[]")
    fehlend = json.loads(z["fehlend"] or "[]")

    t(f"## {z['aktenzeichen']} · {z['ort'] or '?'} · {z['land']}")
    t("")
    t("### Objektdaten mit Quellen")
    t("")
    for feld in ("verkehrswert", "flaeche", "objektart", "wohnungseigentum", "mea",
                 "baujahr", "sanierungsjahr", "denkmal", "innenbesichtigung", "vermietet",
                 "energieklasse", "ist_miete", "hausgeld", "bog_instandsetzung",
                 "vervielfaeltiger", "abt_ii", "einwohner"):
        wert = z[feld] if feld in z.keys() else None
        t(f"- **{feld}**: {wert if wert is not None else 'None'} "
          f"— Quelle: {quellen.get(feld, 'keine')}")
    t("")
    t("### Rechenstand")
    t("")
    for name, wert in (
        ("Status", z["status"]),
        ("Höchstgebot (gestuft)", _euro(z["hoechstgebot"])),
        ("Höchstgebot (ungestuft)", _euro(z["hoechstgebot_roh"])),
        ("Bindende Grenze", z["bindende_grenze"]),
        ("Gesamtinvestition am Boden", _euro(z["gik"])),
        ("Rendite", _prozent(z["rendite"], 2)),
        ("b", _prozent(z["b"])),
        ("b gerechnet", _prozent(z["b_gerechnet"])),
        ("Sanierungspuffer", _euro(z["sanierungspuffer"])),
        ("Bodenmiete", _zahl(z["bodenmiete"], 2, "€/m²")),
        ("Höchstgebot trägt", "nein" if z["traegt_nicht"] else "ja"),
    ):
        t(f"- **{name}**: {wert}")
    t("")
    t("### Regelkaskade")
    t("")
    for befund in kaskade:
        if not isinstance(befund, dict):
            continue
        t(f"- `{befund.get('regel', '?')}` **{befund.get('ergebnis', '?')}** — "
          f"{befund.get('begruendung', '')}")
    t("")
    t("### Offene Punkte")
    t("")
    for eintrag in fehlend or ["keine"]:
        t(f"- {eintrag}")
    t("")
    if z["gutachtenzitat"] or z["zustandstext"]:
        t("### Wörtliche Zitate")
        t("")
        for text in (z["gutachtenzitat"], z["zustandstext"]):
            if text:
                t(f"> {str(text)[:2000]}")
                t("")
    t(HAFTUNG)
    return "\n".join(teile)
