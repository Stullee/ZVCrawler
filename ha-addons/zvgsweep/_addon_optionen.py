"""Uebersetzt die Add-on-Optionen in Umgebungsvariablen.

Home Assistant legt die im Konfigurationsformular gesetzten Optionen unter
/data/options.json ab. Dieses Modul liest sie und setzt daraus die wenigen
Umgebungsvariablen, die konfig.py kennt.

Ausdruecklich NICHT hierueber gesetzt werden Schwellenwerte. Die stehen in
/config/zvg/config.toml, weil nur dort ihre Aenderung einen neuen Regelstand
erzeugt (Grundsatz 3 und Paragraph 12 des Projektauftrags). Eine Add-on-Option ist
eine Betriebsgroesse, keine Regel.

Bewusst ohne bashio: so laeuft dasselbe Abbild auch unter `docker run`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

OPTIONEN_PFAD = Path("/data/options.json")

#: Add-on-Option -> Umgebungsvariable, die konfig.py auswertet.
ABBILDUNG: dict[str, str] = {
    "laufzeit": "ZVG_LAUFZEIT",
    "kontakt": "ZVG_KONTAKT",
    "llm_aktiv": "ZVG_LLM_AKTIV",
    "anthropic_api_key": "ANTHROPIC_API_KEY",
    "protokollstufe": "ZVG_PROTOKOLL",
}


def optionen_als_umgebung() -> dict[str, object]:
    """Liest /data/options.json und setzt die Umgebung. Gibt die Optionen zurueck."""
    if not OPTIONEN_PFAD.exists():
        return {}

    try:
        optionen = json.loads(OPTIONEN_PFAD.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}

    for name, wert in optionen.items():
        if wert is None or wert == "":
            continue

        if name == "laender":
            # Liste -> Kommaliste, die konfig.py zerlegt.
            werte = wert if isinstance(wert, list) else [wert]
            _setze("ZVG_LAENDER", ",".join(str(x) for x in werte))
            continue

        umgebungsname = ABBILDUNG.get(name)
        if umgebungsname is None:
            continue
        if isinstance(wert, bool):
            wert = "true" if wert else "false"
        _setze(umgebungsname, str(wert))

    # Feste Pfade des Add-ons.
    os.environ.setdefault("ZVG_KONFIG_DIR", "/config/zvg")
    os.environ.setdefault("ZVG_DATENBANK", "/data/zvg.sqlite3")
    return optionen


def _setze(name: str, wert: str) -> None:
    """Eine ausdruecklich gesetzte Umgebungsvariable schlaegt die Option.

    So laesst sich mit `docker exec -e` eine einzelne Einstellung uebersteuern,
    ohne die laufende Add-on-Konfiguration anzufassen.
    """
    if name not in os.environ:
        os.environ[name] = wert
