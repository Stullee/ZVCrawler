#!/usr/bin/env python3
"""Erkundet das Justizportal - robots.txt zuerst, dann die Bauform.

Aus der Entwicklungsumgebung ist zvg-portal.de nicht erreichbar. Dieses
Werkzeug laeuft dort, wo es geht: im Add-on oder auf deinem Rechner.

    python3 erkunde_portal.py --land sachsen-anhalt

Es tut drei Dinge, in dieser Reihenfolge, und bricht nach jedem Schritt ab,
der schiefgeht:

  1. robots.txt holen und AUSWERTEN. Untersagt sie den Zugriff, endet das
     Werkzeug hier - mit einer Meldung, die genau das sagt. Dann wird die
     Anbindung nicht eingeschaltet und nicht weitergebaut (Paragraph 13).
  2. Eine Trefferliste holen und den Parser darueber laufen lassen.
  3. Einen Bericht schreiben, der die BAUFORM der Seite beschreibt: welche
     Beschriftungen vorkommen, wie viele Tabellenzeilen es gibt, wie eine
     Zeile aussieht. Damit laesst sich der Parser nachziehen, ohne dass
     jemand die Seite selbst sehen muss.

Der Bericht enthaelt oeffentliche Gerichtsdaten und Seitenstruktur. Alles,
was wie ein Zugangsschluessel aussieht, wird verdeckt - wie im
Diagnosebericht. Trotzdem: vor dem Weitergeben selbst darueberschauen.
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

import diagnose
import konfig
import parse
import zvgportal


def _abschnitt(zeilen: list[str], titel: str) -> None:
    zeilen.append("")
    zeilen.append(f"## {titel}")
    zeilen.append("")


def erkunde(k: konfig.Konfig, land: str) -> tuple[str, bool]:
    """Gibt (Bericht, robots_erlaubt) zurueck."""
    from zvgsweep import Abrufer

    zeilen: list[str] = [
        "# Erkundung Justizportal",
        "",
        f"Erzeugt am {datetime.now().isoformat(timespec='seconds')}",
        f"Bundesland: **{land}**",
    ]

    basis = str(k("sweep.quellen.zvgportal.basis"))
    muster = str(k("sweep.quellen.zvgportal.liste"))
    url = zvgportal.listen_url(basis, land, muster)
    if url is None:
        zeilen.append("")
        zeilen.append(f"**{land} ist im Portal nicht hinterlegt.** Bekannt sind: "
                      + ", ".join(sorted(zvgportal.LANDKUERZEL)))
        return "\n".join(zeilen), False

    abrufer = Abrufer(k)
    _abschnitt(zeilen, "1. robots.txt")
    zeilen.append(f"Geprueft wird: `{url}`")
    zeilen.append("")
    zeilen.append(f"User-Agent: `{diagnose.verdecke(abrufer.user_agent)}`")
    zeilen.append("")

    try:
        erlaubt = abrufer.robots_erlaubt(url)
    except Exception as fehler:              # noqa: BLE001
        zeilen.append(f"**robots.txt nicht auswertbar:** {type(fehler).__name__}: "
                      f"{diagnose.verdecke(str(fehler))[:300]}")
        return "\n".join(zeilen), False

    if not erlaubt:
        zeilen += [
            "## ⛔ robots.txt UNTERSAGT den Zugriff",
            "",
            "Damit endet die Erkundung. Die Anbindung bleibt abgeschaltet und",
            "wird nicht weitergebaut - so steht es im Projektauftrag,",
            "Paragraph 13. Es wird kein einziger weiterer Abruf gemacht.",
            "",
            "Schick diesen Bericht trotzdem; dann steht fest, dass geprueft wurde.",
        ]
        return "\n".join(zeilen), False

    zeilen.append("**Der Zugriff ist erlaubt.** robots.txt untersagt diesen Pfad nicht.")

    # -- 2. Trefferliste ----------------------------------------------------
    _abschnitt(zeilen, "2. Trefferliste")
    try:
        html = abrufer.hole(url)
    except Exception as fehler:              # noqa: BLE001
        zeilen.append(f"**Nicht abrufbar:** {type(fehler).__name__}: "
                      f"{diagnose.verdecke(str(fehler))[:300]}")
        return "\n".join(zeilen), True

    zeilen.append(f"- Antwort: **{len(html):,} Zeichen**".replace(",", "."))
    zeilen.append(f"- `<tr>`-Zeilen: **{len(zvgportal.MUSTER_ZEILE.findall(html))}**")
    zeilen.append(f"- `<table>`: {html.lower().count('<table')}, "
                  f"`<a href`: {html.lower().count('<a href')}")
    zeilen.append(f"- Formulare: {html.lower().count('<form')}")

    text = parse.html_zu_text(html)
    zeilen.append(f"- Text nach Auszeichnung: {len(text):,} Zeichen".replace(",", "."))

    _abschnitt(zeilen, "3. Welche Beschriftungen vorkommen")
    zeilen.append("| Beschriftung | Fundstellen |")
    zeilen.append("|---|---:|")
    for wort in ("Aktenzeichen", "Amtsgericht", "Verkehrswert", "Termin",
                 "Objekt", "Lage", "Anschrift", "Grundbuch", "Gutachten",
                 "aufgehoben", "Anhang", "Zubehör", "Beschreibung"):
        zeilen.append(f"| {wort} | {len(re.findall(wort, text, re.IGNORECASE))} |")

    _abschnitt(zeilen, "4. Was der Parser daraus macht")
    eintraege = zvgportal.parse_liste(html, land)
    zeilen.append(f"**{len(eintraege)} Verfahren erkannt.**")
    if not eintraege:
        zeilen += [
            "",
            "Keines. Moegliche Gruende, in dieser Reihenfolge zu pruefen:",
            "",
            "- Die Suche verlangt ein abgeschicktes Formular; die Adresse in",
            "  `[sweep.quellen.zvgportal] liste` trifft dann die falsche Seite.",
            "- Die Seite baut die Liste nicht aus `<tr>`, sondern anders.",
            "- Es kam eine Fehler- oder Sperrseite zurueck.",
            "",
            "Anfang der Antwort, zum Vergleich:",
            "",
            "```",
            " ".join(diagnose.verdecke(text[:1200]).split())[:1000],
            "```",
        ]
    else:
        zeilen += ["", "| Feld | belegt |", "|---|---:|"]
        for feld in ("aktenzeichen", "gericht", "objektart", "verkehrswert",
                     "termin", "uhrzeit", "ort", "plz", "strasse", "kennung"):
            belegt = sum(1 for e in eintraege if e.get(feld) not in (None, "", []))
            merker = " **← kam nie an**" if not belegt else ""
            zeilen.append(f"| {feld} | {belegt}{merker} |")

        zeilen += ["", "**Die ersten drei Verfahren:**", ""]
        for eintrag in eintraege[:3]:
            zeilen.append(f"- `{eintrag['aktenzeichen']}` · {eintrag.get('ort') or '?'} "
                          f"· VW {eintrag.get('verkehrswert') or '—'} "
                          f"· {eintrag.get('termin') or '—'} {eintrag.get('uhrzeit') or ''}")

        _abschnitt(zeilen, "5. Eine Zeile im Rohtext")
        zeilen += ["Damit laesst sich der Parser nachziehen, ohne die Seite zu sehen.",
                   "", "```",
                   " ".join(diagnose.verdecke(str(eintraege[0].get("roh") or "")).split())[:1500],
                   "```"]

    zeilen += ["", "---", "",
               "Dieser Bericht enthaelt oeffentliche Gerichtsdaten und Seitenstruktur.",
               "Alles, was wie ein Zugangsschluessel aussieht, ist verdeckt."]
    return "\n".join(zeilen), True


def main(argumente: list[str] | None = None) -> int:
    zerleger = argparse.ArgumentParser(description="Erkundet das Justizportal.")
    zerleger.add_argument("--land", default="sachsen-anhalt")
    zerleger.add_argument("--konfig", default=None)
    zerleger.add_argument("--datei", default=None, help="Bericht hierhin schreiben")
    werte = zerleger.parse_args(argumente)

    k = konfig.lade(werte.konfig)
    if str(k("sweep.kontakt", "")).strip() in ("", "kontakt@example.org"):
        print("Ohne echte Kontaktadresse wird nichts abgerufen (Paragraph 13).")
        print("Einzutragen in den Add-on-Optionen unter 'kontakt'.")
        return 2

    bericht, erlaubt = erkunde(k, werte.land)
    ziel = Path(werte.datei) if werte.datei else None
    if ziel is None:
        ordner = Path(str(k("ablage.berichte", ".")))
        ordner.mkdir(parents=True, exist_ok=True)
        ziel = ordner / f"erkundung-portal-{werte.land}.md"
    ziel.write_text(bericht, encoding="utf-8")
    print(bericht)
    print()
    print(f"Geschrieben nach {ziel}")
    return 0 if erlaubt else 1


if __name__ == "__main__":
    raise SystemExit(main())
