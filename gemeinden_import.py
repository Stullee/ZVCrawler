#!/usr/bin/env python3
"""Setzt das amtliche Gemeindeverzeichnis in gemeinden.csv um.

Quelle: Statistisches Bundesamt, Gemeindeverzeichnis-Informationssystem
GV-ISys, Auszug GV100AD. Amtliche Einwohnerzahlen zum Gebietsstand.

    python3 gemeinden_import.py amtlich/GV100AD_31082026.txt

Satzformat (Satzart 60 = Gemeinde), 1-basierte Spalten:

      1-  2  Satzart
      3- 10  Gebietsstand JJJJMMTT
     11- 12  Land
     13      Regierungsbezirk
     14- 15  Kreis
     16- 19  Gemeindeverband
     20- 22  Gemeinde
     23- 72  Gemeindename
     73-122  Zusatz zum Gemeindenamen
    123-124  Textkennzeichen (61 kreisfreie Stadt, 63 Stadt, 64 Gemeinde ...)
    129-139  Flaeche in Hektar
    140-150  Bevoelkerung insgesamt
    151-161  Bevoelkerung maennlich
    166-170  Postleitzahl
    171-175  ***** wenn die Gemeinde mehrere Postleitzahlen hat

Die Spaltengrenzen sind gegen die Datei geprueft und nicht geraten:
Chemnitz 247.252 Einwohner auf 221,03 km2, Plauen 64.893, Greiz 19.136.

Es werden nur die fuenf Suchbundeslaender uebernommen. Gemeinden ohne
Einwohnerzahl (gemeindefreie Gebiete) kommen mit leerem Feld hinein -
sie fuehren dann zu Status 'unvollstaendig', nicht zur Ablehnung.
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

#: Landesschluessel -> Bezeichnung, wie sie der Sweep fuehrt.
LAENDER: dict[str, str] = {
    "12": "brandenburg",
    "13": "mecklenburg-vorpommern",
    "14": "sachsen",
    "15": "sachsen-anhalt",
    "16": "thueringen",
}

SATZART_GEMEINDE = "60"

#: Feldname -> (Anfang, Ende), 1-basiert und einschliesslich.
FELDER: dict[str, tuple[int, int]] = {
    "satzart": (1, 2),
    "gebietsstand": (3, 10),
    "land": (11, 12),
    "rb": (13, 13),
    "kreis": (14, 15),
    "verband": (16, 19),
    "gemeinde": (20, 22),
    "name": (23, 72),
    "zusatz": (73, 122),
    "kennzeichen": (123, 124),
    "flaeche_ha": (129, 139),
    "einwohner": (140, 150),
    "einwohner_maennlich": (151, 161),
    "plz": (166, 170),
    "plz_mehrere": (171, 175),
}


def feld(zeile: str, name: str) -> str:
    anfang, ende = FELDER[name]
    return zeile[anfang - 1:ende].strip()


def ganzzahl(text: str) -> int | None:
    """Fuehrende Nullen weg. Leer oder unlesbar -> None, nie 0."""
    roh = text.strip().lstrip("0")
    if not roh:
        return None
    try:
        return int(roh)
    except ValueError:
        return None


def lies(pfad: Path, laender: dict[str, str]) -> list[dict[str, object]]:
    saetze: list[dict[str, object]] = []
    gebietsstand = ""

    with open(pfad, encoding="utf-8", errors="replace") as quelle:
        for zeile in quelle:
            zeile = zeile.rstrip("\r\n")
            if not zeile.startswith(SATZART_GEMEINDE):
                continue
            land = feld(zeile, "land")
            if land not in laender:
                continue

            gebietsstand = gebietsstand or feld(zeile, "gebietsstand")
            ags = land + feld(zeile, "rb") + feld(zeile, "kreis") + feld(zeile, "gemeinde")
            plz = feld(zeile, "plz")
            if feld(zeile, "plz_mehrere").startswith("*"):
                plz = f"{plz}+"       # die Gemeinde hat mehrere Postleitzahlen

            saetze.append({
                "ort": feld(zeile, "name"),
                "einwohner": ganzzahl(feld(zeile, "einwohner")),
                "land": laender[land],
                "ags": ags,
                "plz": plz,
                "flaeche_km2": (lambda ha: f"{ha / 100:.2f}" if ha else "")(
                    ganzzahl(feld(zeile, "flaeche_ha"))
                ),
            })

    return saetze, gebietsstand   # type: ignore[return-value]


def schreibe(saetze: list[dict[str, object]], gebietsstand: str, ziel: Path,
             quellenname: str) -> None:
    stand = (f"{gebietsstand[:4]}-{gebietsstand[4:6]}-{gebietsstand[6:8]}"
             if len(gebietsstand) == 8 else gebietsstand)

    kopf = f"""# gemeinden.csv - amtliche Einwohnerzahlen fuer Regel B.6 (>= 15.000)
#
# Quelle: {quellenname}
# Statistisches Bundesamt, Gemeindeverzeichnis-Informationssystem GV-ISys,
# Auszug GV100AD. Gebietsstand {stand}.
#
# Erzeugt mit: python3 gemeinden_import.py <GV100AD-Datei>
#
# Diese Werte sind BELEGT. Die Anwendung fuehrt sie als Herkunft 'amtlich'
# und weist sie in der Oberflaeche als belegt aus.
#
# Ein hier fehlender Ort fuehrt NIE zur Ablehnung. B.6 bleibt dann offen
# und das Objekt geht in die Handpruefung (Grundsatz 1). Dasselbe gilt bei
# mehrdeutigen Ortsnamen - "Neustadt" gibt es mehrfach, und geraten wird
# nicht (Grundsatz 2).
#
# Enthalten sind die fuenf Suchbundeslaender. Leeres Einwohnerfeld heisst
# 'nicht ausgewiesen' (gemeindefreie Gebiete), nicht 'null Einwohner'.
# Ein '+' hinter der Postleitzahl heisst: die Gemeinde hat mehrere.
"""
    with open(ziel, "w", newline="", encoding="utf-8") as datei:
        datei.write(kopf)
        schreiber = csv.DictWriter(
            datei,
            fieldnames=["ort", "einwohner", "land", "ags", "plz", "flaeche_km2",
                        "quelle", "stand"],
            delimiter=";",
        )
        schreiber.writeheader()
        for satz in sorted(saetze, key=lambda s: (str(s["land"]), str(s["ort"]))):
            schreiber.writerow({
                **satz,
                "einwohner": satz["einwohner"] if satz["einwohner"] is not None else "",
                "quelle": "Destatis GV100AD",
                "stand": stand,
            })


def main(argumente: list[str] | None = None) -> int:
    zerleger = argparse.ArgumentParser(
        description="Setzt GV100AD in gemeinden.csv um.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    zerleger.add_argument("quelle", help="die GV100AD-Datei")
    zerleger.add_argument("--ziel", default="gemeinden.csv")
    zerleger.add_argument("--alle-laender", action="store_true",
                          help="nicht auf die fuenf Suchbundeslaender einschraenken")
    werte = zerleger.parse_args(argumente)

    pfad = Path(werte.quelle)
    if not pfad.exists():
        print(f"Datei nicht gefunden: {pfad}", file=sys.stderr)
        return 2

    laender = LAENDER
    if werte.alle_laender:
        laender = {f"{n:02d}": f"land_{n:02d}" for n in range(1, 17)} | LAENDER

    saetze, gebietsstand = lies(pfad, laender)
    if not saetze:
        print("Keine Gemeindesaetze (Satzart 60) gefunden. Ist das eine "
              "GV100AD-Datei?", file=sys.stderr)
        return 1

    ziel = Path(werte.ziel)
    schreibe(saetze, gebietsstand, ziel, pfad.name)

    ohne = [s for s in saetze if s["einwohner"] is None]
    ueber = [s for s in saetze if (s["einwohner"] or 0) >= 15000]
    print(f"{len(saetze)} Gemeinden nach {ziel} geschrieben "
          f"(Gebietsstand {gebietsstand}).")
    for land in sorted({str(s["land"]) for s in saetze}):
        anzahl = sum(1 for s in saetze if s["land"] == land)
        gross = sum(1 for s in ueber if s["land"] == land)
        print(f"  {land:26s} {anzahl:5d}, davon {gross:4d} mit 15.000 Einwohnern oder mehr")
    if ohne:
        print(f"  ohne ausgewiesene Einwohnerzahl: {len(ohne)} "
              f"({', '.join(str(s['ort']) for s in ohne[:3])})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
