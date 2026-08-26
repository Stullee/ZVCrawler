"""Aufgaben mit Fristen (Paragraph 11).

Sie entstehen zum Teil selbsttaetig aus Terminen. Alle Fristen stehen in
config.toml unter [aufgaben] - keine im Code.

  Ausloeser                              Aufgabe                      Frist
  neuer Kandidat mit Termin              Amtsgericht anrufen          sofort
  Termin < 30 Tage, Gutachten ungelesen  Akteneinsicht                Termin - 14
  Akteneinsicht erledigt                 WEG-Protokolle anfordern     + 2 Tage
  Status 'treffer'                       Sicherheitsleistung unbar    Termin - 10
  Termin < 7 Tage                        Termin bestaetigen lassen    -

Keine Erinnerungsketten mit Countdown-Charakter (Paragraph 15). Eine Aufgabe hat
eine Frist und einen Status, sonst nichts.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from konfig import Konfig


def als_datum(wert: Any) -> date | None:
    """Deutet einen Terminwert. Nicht deutbar -> None, nie geraten."""
    if wert is None or isinstance(wert, date) and not isinstance(wert, datetime):
        return wert
    if isinstance(wert, datetime):
        return wert.date()
    text = str(wert).strip()
    if not text:
        return None
    for form in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text[: len(form) + 2].strip(), form).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def erzeuge(
    k: Konfig,
    *,
    objekt: dict[str, Any],
    status: str,
    termin: Any = None,
    gutachten_gelesen: bool = False,
    akteneinsicht_erledigt_am: Any = None,
    heute: date | None = None,
) -> list[dict[str, Any]]:
    """Aufgaben, die sich aus dem Zustand eines Objekts ergeben.

    Gibt eine Liste von {titel, beschreibung, faellig, quelle} zurueck.
    Ohne Termin entstehen nur die terminunabhaengigen Aufgaben.
    """
    heute = heute or date.today()
    termintag = als_datum(termin)
    az = objekt.get("aktenzeichen") or "?"
    ort = objekt.get("ort") or "?"
    gericht = objekt.get("gericht") or "das zustaendige Amtsgericht"
    liste: list[dict[str, Any]] = []

    if termintag is None:
        return liste

    tage_bis = (termintag - heute).days

    # 1. Neuer Kandidat mit Termin -> sofort anrufen
    if status in ("treffer", "beobachten", "unvollstaendig"):
        liste.append({
            "titel": f"Amtsgericht anrufen: {az}",
            "beschreibung": (
                f"Bei {gericht} klaeren: Ist das der erste oder der zweite Termin? "
                f"Gibt es einen Einsichtstermin fuer das Verkehrswertgutachten? "
                f"Ist das Fotografieren bei der Einsicht erlaubt? "
                f"Objekt {az} in {ort}, Termin {termintag.isoformat()}."
            ),
            "faellig": heute.isoformat(),
            "quelle": "Termin vorhanden",
        })

    # 2. Termin unter 30 Tagen und Gutachten ungelesen -> Akteneinsicht
    if tage_bis <= int(k("aufgaben.akteneinsicht_ab_tagen")) and not gutachten_gelesen:
        frist = termintag - timedelta(days=int(k("aufgaben.akteneinsicht_frist_vor_termin")))
        liste.append({
            "titel": f"Akteneinsicht: {az}",
            "beschreibung": (
                "Verkehrswertgutachten beim Amtsgericht einsehen. Hausgeld, "
                "Abteilung II und die Ruecklage stehen NUR dort. Ohne diese "
                "Einsicht wird nicht geboten."
            ),
            "faellig": frist.isoformat(),
            "quelle": f"Termin in {tage_bis} Tagen, Gutachten ungelesen",
        })

    # 3. Akteneinsicht erledigt -> WEG-Protokolle beim Verwalter anfordern
    erledigt = als_datum(akteneinsicht_erledigt_am)
    if erledigt is not None:
        frist = erledigt + timedelta(days=int(k("aufgaben.weg_protokolle_nach_tagen")))
        liste.append({
            "titel": f"WEG-Protokolle anfordern: {az}",
            "beschreibung": (
                f"Beim Verwalter die Eigentuemerversammlungsprotokolle der letzten "
                f"{k('regeln.b4.jahre')} Jahre und den Stand der Instandhaltungsruecklage "
                "anfordern (B.4)."
            ),
            "faellig": frist.isoformat(),
            "quelle": "Akteneinsicht erledigt",
        })

    # 4. Status 'treffer' -> Sicherheitsleistung unbar veranlassen
    if status == "treffer":
        frist = termintag - timedelta(days=int(k("aufgaben.sicherheitsleistung_vor_termin")))
        liste.append({
            "titel": f"Sicherheitsleistung veranlassen: {az}",
            "beschreibung": (
                "Sicherheitsleistung nach Paragraph 68 ZVG unbar stellen - Ueberweisung an die "
                "Gerichtskasse oder Bankbuergschaft. Bargeld und Schecks werden nicht "
                "angenommen. Die Ueberweisung muss VOR dem Termin gutgeschrieben sein."
            ),
            "faellig": frist.isoformat(),
            "quelle": "Status treffer",
        })

    # 5. Termin unter 7 Tagen -> beim Gericht bestaetigen lassen
    if tage_bis <= int(k("aufgaben.bestaetigung_ab_tagen")):
        liste.append({
            "titel": f"Termin bestaetigen lassen: {az}",
            "beschreibung": (
                f"Beim Gericht anrufen und bestaetigen lassen, dass der Termin am "
                f"{termintag.isoformat()} stattfindet. Auf einer einzigen Seite "
                "Sachsen-Anhalt waren sechs Termine aufgehoben."
            ),
            "faellig": heute.isoformat(),
            "quelle": f"Termin in {tage_bis} Tagen",
        })

    return liste


def sichern(ablage: Any, objekt_id: int | None, liste: list[dict[str, Any]]) -> int:
    """Legt Aufgaben ab, ohne bestehende zu verdoppeln oder zu ueberschreiben."""
    from db import jetzt

    neu = 0
    with ablage.schreiben() as verbindung:
        for aufgabe in liste:
            vorhanden = verbindung.execute(
                "SELECT id FROM aufgabe WHERE objekt_id IS ? AND titel = ?",
                (objekt_id, aufgabe["titel"]),
            ).fetchone()
            if vorhanden:
                continue
            verbindung.execute(
                "INSERT INTO aufgabe (objekt_id, titel, beschreibung, faellig, status,"
                " quelle, erfasst_am) VALUES (?,?,?,?,?,?,?)",
                (objekt_id, aufgabe["titel"], aufgabe["beschreibung"], aufgabe["faellig"],
                 "offen", aufgabe["quelle"], jetzt()),
            )
            neu += 1
    return neu
