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
    # Die Trefferliste liefert Zeitpunkte als "$D2026-10-15T08:00:00.000Z" -
    # eine Serialisierungsmarke vor dem ISO-Zeitstempel. Ohne dieses
    # Abstreifen war KEIN Termin deutbar und es entstand keine einzige
    # Aufgabe.
    if text.startswith("$D"):
        text = text[2:]
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        pass
    for form in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%Y-%m-%dT%H:%M:%S",
                 "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text[: len(form) + 2].strip(), form).date()
        except ValueError:
            continue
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

    # Ein abgelehntes Objekt erzeugt keine Aufgaben. Welche Status zaehlen,
    # steht in config.toml - nicht hier.
    erlaubt = [str(s) for s in k("aufgaben.nur_fuer_status",
                                 ["treffer", "beobachten", "unvollstaendig"])]
    if status not in erlaubt:
        return []

    az = objekt.get("aktenzeichen") or "?"
    ort = objekt.get("ort") or "?"
    gericht = objekt.get("gericht") or "das zustaendige Amtsgericht"
    liste: list[dict[str, Any]] = []

    if termintag is None:
        return liste

    tage_bis = (termintag - heute).days

    # Ein Termin, der vorbei ist, erzeugt keine Aufgabe mehr. Ohne diese
    # Sperre entstanden Akteneinsichten mit einer Frist in der Vergangenheit -
    # 103 davon standen im Betriebsbericht als "ueberfaellig", obwohl nichts
    # zu tun war. Eine Frist, die nie erfuellbar war, ist keine Aufgabe.
    if tage_bis < 0:
        return liste

    # 1. Termin rueckt naeher -> beim Amtsgericht anrufen
    #    Die Frist haengt am Termin, nicht am Tag des Anlegens. Sonst waere
    #    jede Aufgabe schon am Tag nach ihrer Entstehung ueberfaellig.
    anruf_ab = int(k("aufgaben.anruf_ab_tagen", 45))
    if tage_bis <= anruf_ab:
        frist = max(heute, termintag - timedelta(days=anruf_ab))
        liste.append({
            "titel": f"Amtsgericht anrufen: {az}",
            "beschreibung": (
                f"Bei {gericht} klaeren: Ist das der erste oder der zweite Termin? "
                f"Gibt es einen Einsichtstermin fuer das Verkehrswertgutachten? "
                f"Ist das Fotografieren bei der Einsicht erlaubt? "
                f"Objekt {az} in {ort}, Termin {termintag.isoformat()}."
            ),
            "faellig": frist.isoformat(),
            "quelle": f"Termin in {tage_bis} Tagen",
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
                "SELECT id, status FROM aufgabe WHERE objekt_id IS ? AND titel = ?",
                (objekt_id, aufgabe["titel"]),
            ).fetchone()
            if vorhanden is not None:
                # Eine verfallene Aufgabe lebt wieder auf, wenn ihr Anlass
                # zurueckkommt - etwa weil ein neuer Termin angesetzt wurde
                # oder eine Ablehnung durch einen neuen Regelstand kippt.
                if vorhanden["status"] == "verfallen":
                    verbindung.execute(
                        "UPDATE aufgabe SET status = 'offen', faellig = ? WHERE id = ?",
                        (aufgabe["faellig"], vorhanden["id"]),
                    )
                continue
            verbindung.execute(
                "INSERT INTO aufgabe (objekt_id, titel, beschreibung, faellig, status,"
                " quelle, erfasst_am) VALUES (?,?,?,?,?,?,?)",
                (objekt_id, aufgabe["titel"], aufgabe["beschreibung"], aufgabe["faellig"],
                 "offen", aufgabe["quelle"], jetzt()),
            )
            neu += 1
    return neu


# ---------------------------------------------------------------------------
#  Fortschreibung und Erledigung
# ---------------------------------------------------------------------------

#: Titelanfang -> Objektfelder, die beim Erledigen gesetzt werden.
#: So loest das Abhaken der Akteneinsicht die Folgeaufgabe aus, statt dass
#: der Nutzer sie sich selbst merken muss.
ERLEDIGUNG_SETZT: tuple[tuple[str, dict[str, object]], ...] = (
    ("Akteneinsicht:", {"gutachten_gelesen": True, "akteneinsicht_am": "HEUTE"}),
    ("WEG-Protokolle anfordern:", {"weg_protokolle_eingesehen": True}),
)


def aktualisiere(k: Konfig, ablage: object, heute: date | None = None) -> int:
    """Schreibt die Aufgaben aller Objekte mit Termin fort.

    Wird nach jedem Lauf und beim Start aufgerufen. Fristen wandern mit dem
    Kalender: eine Akteneinsicht entsteht, sobald der Termin naeher als
    dreissig Tage ist - auch ohne neuen Suchlauf.

    Bestehende Aufgaben werden nicht angefasst, nur fehlende ergaenzt.
    """
    heute = heute or date.today()
    neu = 0

    # Der NAECHSTE Termin zaehlt, nicht irgendeiner: fuehrt ein Objekt einen
    # ersten und einen zweiten Termin, haengen alle Fristen am kommenden.
    # Ohne die Auswahl griff hier ein beliebiger Datensatz der Gruppe.
    zeilen = ablage.alle(
        "SELECT o.id, o.aktenzeichen, o.ort, o.gericht, o.gutachten_gelesen,"
        "       o.akteneinsicht_am,"
        "       coalesce("
        "         (SELECT min(t.datum) FROM termin t"
        "           WHERE t.objekt_id = o.id AND t.datum >= ?),"
        "         (SELECT max(t.datum) FROM termin t WHERE t.objekt_id = o.id)"
        "       ) AS termin,"
        "       (SELECT b.status FROM bewertung b WHERE b.objekt_id = o.id"
        "         ORDER BY b.id DESC LIMIT 1) AS status"
        "  FROM objekt o"
        " WHERE (o.aufgehoben IS NULL OR o.aufgehoben = 0)"
        "   AND EXISTS (SELECT 1 FROM termin t"
        "                WHERE t.objekt_id = o.id AND t.datum IS NOT NULL)",
        heute.isoformat(),
    )
    for zeile in zeilen:
        liste = erzeuge(
            k,
            objekt={"aktenzeichen": zeile["aktenzeichen"], "ort": zeile["ort"],
                    "gericht": zeile["gericht"]},
            status=zeile["status"] or "unvollstaendig",
            termin=zeile["termin"],
            gutachten_gelesen=bool(zeile["gutachten_gelesen"]),
            akteneinsicht_erledigt_am=zeile["akteneinsicht_am"],
            heute=heute,
        )
        neu += sichern(ablage, int(zeile["id"]), liste)
    verfallen_lassen(ablage, heute=heute,
                     erlaubte_status=[str(s) for s in k("aufgaben.nur_fuer_status")])
    return neu


def verfallen_lassen(ablage: object, heute: date | None = None,
                     erlaubte_status: list[str] | None = None) -> int:
    """Schliesst offene Aufgaben, deren Anlass weg ist.

    Anlass weg heisst: der Termin ist vorbei, der Termin wurde aufgehoben,
    oder das Objekt steht nicht mehr in einem Status, fuer den ueberhaupt
    Aufgaben entstehen. Solche Aufgaben werden NICHT geloescht, sondern auf
    'verfallen' gesetzt - was einmal dastand, bleibt nachlesbar, und
    kommt der Anlass zurueck, lebt die Aufgabe wieder auf.

    Ohne das waechst die Liste mit jedem Terminkalender weiter: 926 offene
    Aufgaben fuer 189 Objekte, die ueberhaupt noch im Rennen sind.
    """
    from db import jetzt

    heute = heute or date.today()
    # Objekte, deren Status keine Aufgaben mehr rechtfertigt. Ohne
    # erlaubte_status bleibt dieser Zweig aus - die Funktion erfindet
    # keine Statusliste, sie steht in config.toml (Grundsatz 3).
    ausser_status = ""
    werte: list[Any] = [jetzt(), heute.isoformat()]
    if erlaubte_status:
        platz = ",".join("?" * len(erlaubte_status))
        ausser_status = (
            "     UNION"
            "     SELECT o.id FROM objekt o"
            "      WHERE (SELECT b.status FROM bewertung b WHERE b.objekt_id = o.id"
            f"              ORDER BY b.id DESC LIMIT 1) NOT IN ({platz})"
        )
        werte += list(erlaubte_status)

    with ablage.schreiben() as verbindung:
        zeiger = verbindung.execute(
            "UPDATE aufgabe SET status = 'verfallen', erledigt_am = ?"
            " WHERE status = 'offen' AND objekt_id IS NOT NULL"
            "   AND objekt_id IN ("
            "     SELECT o.id FROM objekt o WHERE o.aufgehoben = 1"
            "     UNION"
            "     SELECT o.id FROM objekt o"
            "      WHERE EXISTS (SELECT 1 FROM termin t WHERE t.objekt_id = o.id"
            "                     AND t.datum IS NOT NULL)"
            "        AND NOT EXISTS (SELECT 1 FROM termin t WHERE t.objekt_id = o.id"
            "                         AND t.datum >= ?)"
            + ausser_status +
            "   )",
            werte,
        )
    return int(zeiger.rowcount or 0)


def erledige(ablage: object, aufgabe_id: int, k: Konfig | None = None,
             heute: date | None = None) -> bool:
    """Hakt eine Aufgabe ab und zieht die Folgen daraus.

    Das Erledigen der Akteneinsicht setzt am Objekt fest, dass das Gutachten
    gelesen ist - und erzeugt damit die Aufgabe, die WEG-Protokolle
    anzufordern.
    """
    from db import jetzt

    heute = heute or date.today()
    aufgabe = ablage.eine("SELECT * FROM aufgabe WHERE id = ?", aufgabe_id)
    if aufgabe is None:
        return False

    with ablage.schreiben() as verbindung:
        verbindung.execute(
            "UPDATE aufgabe SET status = 'erledigt', erledigt_am = ? WHERE id = ?",
            (jetzt(), aufgabe_id),
        )

    objekt_id = aufgabe["objekt_id"]
    if objekt_id is None:
        return True

    for anfang, felder in ERLEDIGUNG_SETZT:
        if not str(aufgabe["titel"]).startswith(anfang):
            continue
        for feld, wert in felder.items():
            ablage.objekt_merkmal(
                objekt_id, feld,
                heute.isoformat() if wert == "HEUTE" else wert,
                herkunft="handeintrag",
            )

    if k is not None:
        aktualisiere(k, ablage, heute=heute)
    return True


def oeffne(ablage: object, aufgabe_id: int) -> bool:
    """Macht eine Erledigung rueckgaengig.

    Die am Objekt gesetzten Merkmale bleiben stehen - was einmal eingesehen
    wurde, bleibt eingesehen. Wer sich vertan hat, setzt es am Objekt zurueck.
    """
    with ablage.schreiben() as verbindung:
        zeiger = verbindung.execute(
            "UPDATE aufgabe SET status = 'offen', erledigt_am = NULL WHERE id = ?",
            (aufgabe_id,),
        )
    return zeiger.rowcount > 0
