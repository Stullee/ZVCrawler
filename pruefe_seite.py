#!/usr/bin/env python3
"""Prueft den Parser gegen eine echt heruntergeladene Seite.

Aus der Entwicklungsumgebung ist zvgscout.com nicht erreichbar. Dieses
Werkzeug laeuft dort, wo es geht - auf deinem Rechner.

  1. Seite herunterladen (mit ECHTER Kontaktadresse):

     curl -A "zvgsweep/0.1 (deine@adresse.example)" \
       https://zvgscout.com/zwangsversteigerungen/b_land_14/sachsen \
       > fixtures/echt_sachsen.html

  2. Pruefen:

     python3 pruefe_seite.py fixtures/echt_sachsen.html --land sachsen

  3. Erwartet werden rund 28 Zeilen. Kommt 0 heraus, sagt dieses Werkzeug,
     WORAN es liegt - ob die Seite ihre Daten als JSON mitliefert und in
     welcher Bauform.

Zum Abgleich einer Detailseite:

     python3 pruefe_seite.py fixtures/echt_detail.html --detail
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import parse


def bericht_liste(html: str, land: str) -> int:
    print(f"Datei gelesen: {len(html):,} Zeichen".replace(",", "."))
    print()

    # --- Welche Bauform liefert die Seite? ---------------------------------
    daten = parse.next_data(html)
    bruchstuecke = parse.next_flight(html)
    print("Vorhandene Bauformen:")
    print(f"  __NEXT_DATA__          {'ja' if daten is not None else 'nein'}")
    print(f"  self.__next_f.push     {len(bruchstuecke)} Bruchstueck(e)")
    print(f"  <a>-Verweise           {html.count('<a ')}")
    print()

    objekte = parse.parse_liste(html, land)
    if not objekte:
        print("KEINE OBJEKTE ERKANNT.")
        print()
        if daten is None and not bruchstuecke:
            print("Die Seite liefert kein auffindbares JSON. Moegliche Gruende:")
            print("  - Die Seite rendert erst im Browser (dann braucht es einen Browser).")
            print("  - Das Skript-Kennzeichen hat sich geaendert; in parse.py sind")
            print("    MUSTER_NEXT_DATA und MUSTER_NEXT_FLIGHT nachzuziehen.")
            print("  - Es kam eine Fehler- oder Sperrseite zurueck. Pruefe den Anfang:")
            print()
            print("   ", " ".join(html[:400].split())[:300])
        else:
            print("JSON ist vorhanden, aber kein Knoten sah wie ein Objekt aus.")
            print("In parse.py sind die Aliasnamen in FELD_ALIASE nachzuziehen.")
            print("Die haeufigsten Schluessel im JSON:")
            for name, anzahl in _haeufige_schluessel(daten if daten is not None else bruchstuecke):
                print(f"    {anzahl:4d}x  {name}")
        return 1

    print(f"{len(objekte)} Objekte erkannt. Die ersten fuenf:")
    print()
    for objekt in objekte[:5]:
        vw = objekt["verkehrswert"]
        vw_text = f"{vw:,.0f} EUR".replace(",", ".") if vw is not None else "— (offen)"
        print(f"  {objekt['aktenzeichen']:<22} {str(objekt['ort'] or '—'):<16} {vw_text:>16}")
        if objekt.get("objektart"):
            print(f"      Objektart: {objekt['objektart']}")
        if objekt.get("termin"):
            print(f"      Termin:    {objekt['termin']}")
        if objekt.get("url"):
            print(f"      Verweis:   {objekt['url']}")
    print()

    ohne_vw = [o for o in objekte if o["verkehrswert"] is None]
    ohne_ort = [o for o in objekte if not o["ort"]]
    print("Vollstaendigkeit:")
    print(f"  ohne Verkehrswert   {len(ohne_vw):3d}  (gehen in die Handpruefung, kein Fehler)")
    print(f"  ohne Ort            {len(ohne_ort):3d}")
    print(f"  Bauform             {objekte[0]['quelle']}")
    print()
    print("Gleiche die Zahl mit der Angabe der Seite ab. Die Trefferliste fuehrt")
    print("28 bis 30 Objekte je Seite. Stimmt es, ist Phase 1 erledigt - lege die")
    print("Datei als fixtures/echt_sachsen.html ab, dann laeuft der Test")
    print("TestEchteSeite in test_parse.py mit.")
    return 0


def bericht_detail(html: str) -> int:
    ergebnis = parse.parse_detail(html)
    print(f"Text gewonnen: {len(ergebnis['text']):,} Zeichen".replace(",", "."))
    print(f"JSON vorhanden: {'ja' if ergebnis['json'] is not None else 'nein'}")
    print()
    print(f"PDF-Verweise ({len(ergebnis['pdf_links'])}):")
    for verweis in ergebnis["pdf_links"][:10]:
        print(f"  {verweis}")
    print()
    print("Erkannte Abschnitte:")
    for name, inhalt in ergebnis["abschnitte"].items():
        print(f"  {name:<32} {len(inhalt):6d} Zeichen")
    print()
    print("ACHTUNG Falle 1: Der KI-Analyse-Block ist teilweise Attrappe.")
    print("Auswertbar sind nur: Allgemeine Informationen, Quellen Beschreibung,")
    print("Gerichtsinformationen, Dateien. 'Grundbuch' traegt das KI-Label,")
    print("enthielt bisher aber echte Werte - uebernehmen und als ungeprueft")
    print("markieren.")
    return 0


def _haeufige_schluessel(daten: object, grenze: int = 15) -> list[tuple[str, int]]:
    zaehler: dict[str, int] = {}
    for knoten in parse._durchlaufe(daten):
        for name in knoten:
            zaehler[str(name)] = zaehler.get(str(name), 0) + 1
    return sorted(zaehler.items(), key=lambda paar: -paar[1])[:grenze]


def main(argumente: list[str] | None = None) -> int:
    zerleger = argparse.ArgumentParser(
        description="Prueft den Parser gegen eine heruntergeladene Seite.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    zerleger.add_argument("datei", help="die heruntergeladene HTML-Datei")
    zerleger.add_argument("--land", default="sachsen", help="Bundesland der Trefferliste")
    zerleger.add_argument("--detail", action="store_true", help="Datei ist eine Detailseite")
    zerleger.add_argument("--json", action="store_true", help="Ergebnis als JSON ausgeben")
    werte = zerleger.parse_args(argumente)

    pfad = Path(werte.datei)
    if not pfad.exists():
        print(f"Datei nicht gefunden: {pfad}", file=sys.stderr)
        return 2
    html = pfad.read_text(encoding="utf-8", errors="replace")

    if werte.json:
        ergebnis = (parse.parse_detail(html) if werte.detail
                    else parse.parse_liste(html, werte.land))
        print(json.dumps(ergebnis, ensure_ascii=False, indent=2, default=str))
        return 0

    print("=" * 72)
    print(f"  {pfad}")
    print("=" * 72)
    print()
    return bericht_detail(html) if werte.detail else bericht_liste(html, werte.land)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        # Abgeschnittene Ausgabe (etwa durch `| head`) ist kein Fehler.
        import os
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        raise SystemExit(0)
