"""Startpunkt des Add-ons.

Uebersetzt /data/options.json in Umgebungsvariablen, legt die Verzeichnisse
an, schreibt fehlende Vorlagen und startet denselben Dienst wie ueberall
sonst - `dienst.py`. Es gibt keinen Add-on-Sonderweg im Code.
"""

from __future__ import annotations

import logging
import shutil
import sys
from pathlib import Path

from _addon_optionen import optionen_als_umgebung

log = logging.getLogger("zvg.addon")


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        stream=sys.stdout,
    )

    optionen = optionen_als_umgebung()

    konfig_dir = Path("/config/zvg")
    for verzeichnis in (konfig_dir, konfig_dir / "dokumente", Path("/share/zvg")):
        verzeichnis.mkdir(parents=True, exist_ok=True)

    # Vorlagen anlegen, falls sie fehlen. Vorhandene Dateien bleiben
    # unangetastet - ein Update ueberschreibt die Nutzerfassung nie.
    for name in ("config.toml", "gemeinden.csv"):
        ziel = konfig_dir / name
        quelle = Path("/app") / name
        if not ziel.exists() and quelle.exists():
            shutil.copy2(quelle, ziel)
            log.info("Vorlage %s nach %s geschrieben.", name, konfig_dir)

    quell_dokumente = Path("/app/dokumente")
    if quell_dokumente.is_dir():
        for datei in quell_dokumente.iterdir():
            ziel = konfig_dir / "dokumente" / datei.name
            if datei.is_file() and not ziel.exists():
                shutil.copy2(datei, ziel)

    # Paragraph 13: Echter User-Agent mit Kontaktadresse. Ohne sie wird nicht
    # abgerufen - die Oberflaeche startet trotzdem, damit der Nutzer sieht,
    # was fehlt.
    kontakt = str(optionen.get("kontakt") or "").strip()
    if not kontakt:
        log.warning("=" * 72)
        log.warning("Es ist KEINE Kontaktadresse gesetzt.")
        log.warning("Die Oberflaeche startet, aber es wird nichts abgerufen: ein")
        log.warning("Abruf ohne Kontaktadresse im User-Agent waere unanstaendig.")
        log.warning("Nachzutragen unter Einstellungen -> Add-ons -> ZVG-Assistent")
        log.warning("-> Konfiguration -> kontakt.")
        log.warning("=" * 72)

    log.info("Konfiguration: %s", konfig_dir / "config.toml")
    log.info("Kein Gebot ohne Akteneinsicht.")

    argumente: list[str] = []
    if str(optionen.get("protokollstufe") or "").lower() == "debug":
        argumente.append("--ausfuehrlich")

    from dienst import main as dienst_main
    return dienst_main(argumente)


if __name__ == "__main__":
    raise SystemExit(main())
