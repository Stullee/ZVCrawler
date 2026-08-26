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

import json
import logging
from datetime import date
from typing import Any

from db import Ablage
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

    quellen: dict[str, str] = json.loads(z["quelle_je_feld"] or "{}")
    kaskade: list[dict[str, Any]] = json.loads(z["kaskade"] or "[]")
    warnungen: list[str] = json.loads(z["warnungen"] or "[]")
    fehlend: list[str] = json.loads(z["fehlend"] or "[]")
    traegt_nicht = bool(z["traegt_nicht"])

    termin = ablage.eine(
        "SELECT * FROM termin WHERE objekt_id = ? ORDER BY datum LIMIT 1", objekt_id
    )
    aufgaben = ablage.alle(
        "SELECT * FROM aufgabe WHERE objekt_id = ? AND status = 'offen'"
        " ORDER BY faellig", objekt_id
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
        t(f"> Zur Orientierung, **nicht als Gebotsgrenze**: die reine Kassenrechnung")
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

    # ---- 6  K.-o.-Prüfung --------------------------------------------------
    t("## 6 · K.-o.-Prüfung B.1 bis B.10")
    t("")
    t("| | Regel | Ergebnis | Begründung |")
    t("|---|---|---|---|")
    for befund in kaskade:
        zeichen = {"erfuellt": "✓", "verletzt": "✗", "offen": "?", "warnung": "!",
                   "n/a": "–"}.get(befund["ergebnis"], "?")
        zusatz = " _(Warnflagge)_" if befund["modus"] == "warnung" else ""
        begruendung = befund["begruendung"].replace("|", "\\|")
        t(f"| {zeichen} | {befund['regel']} | {befund['ergebnis']}{zusatz} | {begruendung} |")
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
    for warnung in warnungen:
        t(f"- {warnung}")
    if z["zustandstext"] or z["gutachtenzitat"]:
        t("")
        t("### Wörtlich aus dem Gutachten")
        t("")
        for text in (z["gutachtenzitat"], z["zustandstext"]):
            if text:
                t(f"> {str(text)[:1500]}")
                t("")
    if not warnungen and not z["zustandstext"]:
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


def _hausgeldvorrecht(k: Konfig, z: Any) -> float | None:
    if z["verkehrswert"] is None:
        return None
    if z["wohnungseigentum"]:
        return float(k("gik.hausgeldvorrecht_anteil")) * float(z["verkehrswert"])
    return 0.0


def _nk_satz(k: Konfig, z: Any) -> str:
    try:
        satz, belegt = k.nebenkostensatz(z["land"], z["hoechstgebot"] or 0.0)
    except Exception:      # noqa: BLE001
        return "—"
    return f"{satz * 100:.1f} %".replace(".", ",") + ("" if belegt else ", NICHT belegt")


def _staffel(k: Konfig, z: Any) -> str:
    """Gebotsstaffel ueber Gebotshoehen mal Mietansatz."""
    from regeln import gesamtinvestition, rendite

    vw = z["verkehrswert"]
    if not vw:
        return "_Ohne Verkehrswert nicht berechenbar._"

    puffer = float(z["sanierungspuffer"] or 0)
    we = bool(z["wohnungseigentum"])
    miete = z["jahreskaltmiete"]
    b = float(z["b"] or k("bewirtschaftung.pauschale"))

    stufen = [float(vw) * anteil for anteil in (0.40, 0.50, 0.60, 0.70, 0.80)]
    if z["hoechstgebot"]:
        stufen.append(float(z["hoechstgebot"]))
    stufen = sorted(set(round(s) for s in stufen if s > 0))

    zeilen = ["| Gebot | Anteil VW | Nebenkosten | Gesamtinvestition | in der Kasse | Rendite |",
              "|---:|---:|---:|---:|:---:|---:|"]
    for gebot in stufen:
        gik, satz, _ = gesamtinvestition(
            k, gebot=float(gebot), land=z["land"], verkehrswert=float(vw),
            puffer=puffer, wohnungseigentum=we,
        )
        rend = rendite(k, jahreskaltmiete=miete, gik=gik, b=b)
        passt = "ja" if gik <= k.kassengrenze else "**nein**"
        zeilen.append(
            f"| {_euro(gebot)} | {gebot / float(vw) * 100:.0f} % | "
            f"{satz * 100:.1f} % | {_euro(gik)} | {passt} | {_prozent(rend, 2)} |"
        )
    if miete is None:
        zeilen.append("")
        zeilen.append("_Renditespalte leer: keine belegte Ist-Miete. Es wird nicht geschätzt._")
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
        t(f"- `{befund['regel']}` **{befund['ergebnis']}** — {befund['begruendung']}")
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
