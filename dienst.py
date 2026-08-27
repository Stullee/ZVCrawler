"""Der Dauerdienst: Oberflaeche plus Zeitplan.

Ein gewoehnlicher Docker-Dienst. Home Assistant ist Verpackung, keine
Voraussetzung - `docker run` muss ohne Supervisor funktionieren.

    python3 dienst.py                      # Oberflaeche und Zeitplan
    python3 dienst.py --kein-zeitplan      # nur die Oberflaeche
    python3 dienst.py --sofort             # beim Start einmal laufen

Der Zeitplan ist eine schlichte Schleife, kein Cron: der Dienst prueft
jede Minute, ob die eingestellte Uhrzeit erreicht ist.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import konfig
import web
from db import Ablage, spaltengrenzen
from git_ablage import GitAblage

log = logging.getLogger("zvg.dienst")

_ende = threading.Event()


def _abschied(signalnummer: int, rahmen: object) -> None:   # noqa: ARG001
    log.info("Signal %s empfangen - Dienst wird beendet", signalnummer)
    _ende.set()


def zeitplan(k: konfig.Konfig, ablage: Ablage) -> None:
    """Schleife, die zur eingestellten Uhrzeit einen Lauf ausloest."""
    from zvgsweep import Sweep

    uhrzeit = str(k("sweep.laufzeit", "05:30"))
    try:
        stunde, minute = (int(x) for x in uhrzeit.split(":"))
    except ValueError:
        log.error("sweep.laufzeit = %r ist keine Uhrzeit. Der Zeitplan bleibt aus.", uhrzeit)
        return

    log.info("Zeitplan aktiv: taeglich um %02d:%02d", stunde, minute)
    zuletzt: str | None = None

    while not _ende.is_set():
        jetzt = datetime.now()
        marke = jetzt.strftime("%Y-%m-%d")
        if jetzt.hour == stunde and jetzt.minute == minute and zuletzt != marke:
            zuletzt = marke
            log.info("Zeitplan loest einen Suchlauf aus")
            try:
                Sweep(k, ablage).lauf()
            except Exception:      # noqa: BLE001 - der Dienst darf nicht sterben
                log.exception("Geplanter Suchlauf fehlgeschlagen")
                # Der Lauf ist gescheitert - die Fristen laufen trotzdem
                # weiter und muessen fortgeschrieben werden.
                try:
                    import aufgaben
                    aufgaben.aktualisiere(k, ablage)
                except Exception:  # noqa: BLE001
                    log.exception("Fristen konnten nicht fortgeschrieben werden")
        _ende.wait(30)


def main(argumente: list[str] | None = None) -> int:
    zerleger = argparse.ArgumentParser(description="ZVG-Assistent")
    zerleger.add_argument("--konfig", default=None)
    zerleger.add_argument("--datenbank", default=None)
    zerleger.add_argument("--port", type=int, default=None)
    zerleger.add_argument("--kein-zeitplan", action="store_true")
    zerleger.add_argument("--sofort", action="store_true", help="beim Start einmal laufen")
    zerleger.add_argument("--ausfuehrlich", action="store_true")
    werte = zerleger.parse_args(argumente)

    logging.basicConfig(
        level=logging.DEBUG if werte.ausfuehrlich else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    # Warnungen und Fehler mitschreiben, damit der Diagnosebericht sagen
    # kann, WAS schieflief - nicht nur, dass etwas schieflief.
    import diagnose
    diagnose.ring_einhaengen()

    # Fehlen config.toml oder gemeinden.csv am Ablageort, wird eine Vorlage
    # geschrieben. Vorhandene Dateien werden nie angefasst.
    konfig_dir = os.environ.get("ZVG_KONFIG_DIR")
    if konfig_dir and werte.konfig is None:
        angelegt = konfig.vorlagen_anlegen(konfig_dir)
        for pfad in angelegt:
            log.info("Vorlage angelegt: %s", pfad)

    k = konfig.lade(werte.konfig)

    # Schluessel nachtragen, die in der Auslieferung dazugekommen sind.
    # config.toml wird bei einem Update absichtlich nie ueberschrieben -
    # ohne diesen Nachtrag bliebe jede neue Einstellung stillschweigend
    # wirkungslos, und Abschnitte, die es noch gar nicht gab, liessen die
    # Dossier-Erzeugung abbrechen. Vorhandene Werte bleiben unberuehrt.
    try:
        nachgetragen, sicherung = konfig.ergaenze_fehlende(k.pfad)
    except konfig.KonfigFehler as fehler:
        log.error("Konfiguration konnte nicht ergaenzt werden: %s", fehler)
        nachgetragen, sicherung = [], None
    if nachgetragen:
        log.warning(
            "%d Einstellung(en) in %s nachgetragen, die in der Auslieferung "
            "dazugekommen sind: %s. Die bisherige Fassung liegt als %s daneben.",
            len(nachgetragen), k.pfad, ", ".join(nachgetragen),
            sicherung.name if sicherung else "—",
        )
        k = konfig.lade(werte.konfig)

    log.info("Konfiguration aus %s (Prüfsumme %s)", k.pfad, k.datei_hash[:16])

    datenbank = werte.datenbank or str(k("ablage.datenbank"))
    ablage = Ablage(datenbank, grenzen=spaltengrenzen(k))
    log.info("Datenbank: %s", datenbank)

    for verzeichnis in (k("ablage.berichte", None), k("ablage.dokumente", None)):
        if verzeichnis:
            Path(str(verzeichnis)).mkdir(parents=True, exist_ok=True)

    git = GitAblage(k)
    if git.anlegen():
        git.sichern("Dienst gestartet")

    stand = k.regelstand()
    regelstand_id, neu = ablage.regelstand_sichern(stand)
    if neu:
        kippend = ablage.kippende_ablehnungen(regelstand_id)
        log.info("Neuer Regelstand Nr. %d (%s).", regelstand_id, stand.datei_hash[:16])
        if kippend:
            log.warning(
                "%d frühere Ablehnungen stammen aus einem anderen Regelstand und sind "
                "neu zu prüfen. Sichtbar unter 'Regeln'.", len(kippend)
            )

    # Fristen einmal beim Start fortschreiben - der Dienst kann tagelang
    # gelaufen sein, ohne dass ein Suchlauf etwas Neues gefunden hat.
    import aufgaben
    neue = aufgaben.aktualisiere(k, ablage)
    if neue:
        log.info("%d neue Aufgabe(n) aus den Terminen abgeleitet", neue)

    from zvgsweep import kontakt_taugt
    if not kontakt_taugt(str(k("sweep.kontakt", ""))):
        log.warning(
            "Die Kontaktadresse ist %r und damit keine echte Adresse. Es wird "
            "NICHTS abgerufen, bis sie gesetzt ist (Paragraph 13). Der Dienst "
            "laeuft trotzdem, damit sie eingetragen werden kann - in den "
            "Add-on-Optionen unter 'kontakt' oder in %s unter [sweep] kontakt.",
            str(k("sweep.kontakt", "")), k.pfad,
        )

    server = web.starte(k, ablage, werte.port)
    log.info("Oberfläche erreichbar auf Port %s", server.server_address[1])

    signal.signal(signal.SIGTERM, _abschied)
    signal.signal(signal.SIGINT, _abschied)

    if werte.sofort:
        from zvgsweep import Sweep
        threading.Thread(
            target=lambda: _sofortlauf(k, ablage), name="zvg-sofort", daemon=True
        ).start()

    if not werte.kein_zeitplan:
        threading.Thread(target=zeitplan, args=(k, ablage), name="zvg-zeitplan",
                         daemon=True).start()

    try:
        while not _ende.is_set():
            _ende.wait(1)
    except KeyboardInterrupt:
        pass
    finally:
        log.info("Dienst wird beendet")
        server.shutdown()
        ablage.schliessen()
    return 0


def _sofortlauf(k: konfig.Konfig, ablage: Ablage) -> None:
    from zvgsweep import Sweep
    try:
        Sweep(k, ablage).lauf()
    except Exception:      # noqa: BLE001
        log.exception("Sofortlauf fehlgeschlagen")


if __name__ == "__main__":
    raise SystemExit(main())
