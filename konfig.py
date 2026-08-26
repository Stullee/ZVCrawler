"""Konfiguration und Regelstaende.

Grundsatz 3: Alle Schwellenwerte stehen in config.toml, keiner im Code.
Dieses Modul laedt die Datei, bildet ihre Pruefsumme und fuehrt darueber
die Regelstaende - damit jede Bewertung sagen kann, unter welcher Fassung
des Regelwerks sie entstanden ist.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Iterator

# Die mitgelieferte Vorlage. Fehlt config.toml am Ablageort, wird sie
# von hier kopiert - ein Update ueberschreibt die Nutzerfassung nie.
VORLAGE_KONFIG = Path(__file__).with_name("config.toml")
VORLAGE_GEMEINDEN = Path(__file__).with_name("gemeinden.csv")


class KonfigFehler(Exception):
    """Die Konfiguration ist unbrauchbar. Der Lauf darf nicht starten."""


class _Fehlt:
    """Sentinel: der Aufrufer hat keinen Ersatzwert uebergeben."""

    def __repr__(self) -> str:  # pragma: no cover - nur fuer Fehlermeldungen
        return "<kein Ersatzwert>"


FEHLT = _Fehlt()


@dataclass(frozen=True)
class Regelstand:
    """Eine Fassung des Regelwerks.

    datei_hash identifiziert die Fassung; id vergibt die Datenbank.
    """

    datei_hash: str
    datum: str
    aenderung: str
    begruendung: str
    id: int | None = None
    #: Alle Einstellungen flach als Punktpfad -> Wert. Damit laesst sich
    #: sagen, WAS sich gegenueber dem vorigen Stand geaendert hat. Ohne das
    #: stehen drei Regelstaende mit derselben Begruendung nebeneinander und
    #: niemand weiss mehr, welche Schwelle verschoben wurde.
    werte: dict[str, Any] = field(default_factory=dict)


class Konfig:
    """Gelesene config.toml mit Zugriff ueber Punktpfade.

    Absichtlich keine Vorbelegungen im Code: fehlt ein Schluessel, ist das
    ein Konfigurationsfehler und kein stiller Ersatzwert. Nur wo der Aufrufer
    ausdruecklich einen Ersatzwert uebergibt, wird er verwendet.
    """

    def __init__(self, daten: dict[str, Any], pfad: Path) -> None:
        self.daten = daten
        self.pfad = pfad
        self.datei_hash = pruefsumme(pfad)
        self.ueberschrieben: list[str] = []
        self._aus_umgebung()

    def _aus_umgebung(self) -> None:
        """Uebernimmt die wenigen Werte, die das Add-on als Option fuehrt.

        Nur Betriebsgroessen - Uhrzeit, Laender, Kontaktadresse, Modellschalter.
        SCHWELLENWERTE WERDEN NIE aus der Umgebung gesetzt: sie gehoeren in
        config.toml, weil nur dort ihre Aenderung einen neuen Regelstand
        erzeugt (Grundsatz 3 und Paragraph 12).

        Die Pruefsumme bleibt die der DATEI - eine geaenderte Add-on-Option
        ist kein neuer Regelstand.
        """
        umgebung = (
            ("ZVG_LAUFZEIT", ("sweep", "laufzeit"), str),
            ("ZVG_KONTAKT", ("sweep", "kontakt"), str),
            ("ZVG_LAENDER", ("sweep", "laender"), _liste),
            ("ZVG_LLM_AKTIV", ("llm", "aktiv"), _wahrheit),
            ("ZVG_PORT", ("web", "port"), int),
            ("ZVG_DATENBANK", ("ablage", "datenbank"), str),
            # Setzt ZVG_KONFIG_DIR, folgt ablage.konfig_dir mit. Sonst suchte
            # die Anwendung die Konfiguration am einen Ort und schriebe ihre
            # Vorlagen an den anderen.
            ("ZVG_KONFIG_DIR", ("ablage", "konfig_dir"), str),
        )
        for name, pfad, wandler in umgebung:
            roh = os.environ.get(name)
            if roh is None or roh.strip() in ("", "null"):
                continue
            try:
                wert = wandler(roh)
            except (TypeError, ValueError):
                continue
            knoten = self.daten
            for teil in pfad[:-1]:
                knoten = knoten.setdefault(teil, {})
            knoten[pfad[-1]] = wert
            self.ueberschrieben.append(".".join(pfad))

    # -- Zugriff ------------------------------------------------------------

    def __call__(self, pfad: str, ersatz: Any = FEHLT) -> Any:
        """Liest 'sanierung.puffer_normal' aus der Konfiguration."""
        knoten: Any = self.daten
        for teil in pfad.split("."):
            if not isinstance(knoten, dict) or teil not in knoten:
                if ersatz is not FEHLT:
                    return ersatz
                raise KonfigFehler(
                    f"Schluessel '{pfad}' fehlt in {self.pfad}. "
                    "Schwellenwerte gehoeren in die Konfiguration, nicht in den Code."
                )
            knoten = knoten[teil]
        return knoten

    def abschnitt(self, pfad: str) -> dict[str, Any]:
        wert = self(pfad)
        if not isinstance(wert, dict):
            raise KonfigFehler(f"'{pfad}' ist kein Abschnitt in {self.pfad}.")
        return wert

    # -- Regelstand ---------------------------------------------------------

    def regelstand(self, aenderung: str = "") -> Regelstand:
        return Regelstand(
            datei_hash=self.datei_hash,
            datum=date.today().isoformat(),
            aenderung=aenderung,
            begruendung=str(self("regelstand_begruendung", "")),
            werte=self.flach(),
        )

    def flach(self) -> dict[str, Any]:
        """Alle Einstellungen als Punktpfad -> Wert, ohne Abschnitte."""
        ergebnis: dict[str, Any] = {}

        def geh(knoten: Any, praefix: str) -> None:
            if isinstance(knoten, dict):
                for name, wert in knoten.items():
                    geh(wert, f"{praefix}.{name}" if praefix else str(name))
            else:
                ergebnis[praefix] = knoten

        geh(self.daten, "")
        return ergebnis

    # -- Abgeleitete Groessen, die ueberall gebraucht werden -----------------

    @property
    def kassengrenze(self) -> float:
        """Eigenkapital abzueglich Mindestreserve."""
        return float(self("kasse.eigenkapital")) - float(self("kasse.mindestreserve"))

    def nebenkostensatz(self, land: str, gebot: float) -> tuple[float, bool]:
        """Nebenkostensatz fuer ein Gebot in einem Land.

        Gibt (Satz, belegt) zurueck. belegt=False heisst: der Satz ist aus der
        Grunderwerbsteuer fortgeschrieben und vor dem Gebot gegenzupruefen.
        """
        kuerzel = landkuerzel(land)
        try:
            block = self.abschnitt(f"nebenkosten.{kuerzel}")
        except KonfigFehler as fehler:
            raise KonfigFehler(
                f"Kein Nebenkostensatz fuer Land '{land}' ({kuerzel}) hinterlegt."
            ) from fehler
        if gebot >= float(self("nebenkosten.grenze_hoch")):
            satz = block["satz_hoch"]
        elif gebot >= float(self("nebenkosten.grenze_mittel")):
            satz = block["satz_mittel"]
        else:
            satz = block["satz_niedrig"]
        return float(satz), bool(block.get("belegt", False))

    def regel(self, name: str) -> dict[str, Any]:
        """Ein Regelblock, z. B. 'b1'. Fehlt er, gilt die Regel als abgeschaltet."""
        try:
            return self.abschnitt(f"regeln.{name}")
        except KonfigFehler:
            return {"aktiv": False, "modus": "ko", "titel": name.upper()}


LANDKUERZEL = {
    "sachsen": "sn",
    "sachsen-anhalt": "st",
    "sachsenanhalt": "st",
    "thueringen": "th",
    "thüringen": "th",
    "brandenburg": "bb",
    "mecklenburg-vorpommern": "mv",
    "mecklenburgvorpommern": "mv",
    "mecklenburg vorpommern": "mv",
    "sn": "sn",
    "st": "st",
    "th": "th",
    "bb": "bb",
    "mv": "mv",
}


def landkuerzel(land: str | None) -> str:
    """Normiert eine Landesbezeichnung auf ihr zweistelliges Kuerzel."""
    if not land:
        raise KonfigFehler("Kein Bundesland angegeben.")
    schluessel = land.strip().lower().replace("_", "-")
    if schluessel in LANDKUERZEL:
        return LANDKUERZEL[schluessel]
    raise KonfigFehler(f"Unbekanntes Bundesland: {land!r}")


def _liste(roh: str) -> list[str]:
    return [teil.strip() for teil in roh.replace(";", ",").split(",") if teil.strip()]


def _wahrheit(roh: str) -> bool:
    return roh.strip().lower() in ("1", "true", "wahr", "ja", "yes", "on")


def pruefsumme(pfad: Path) -> str:
    """SHA-256 einer Datei - die Kennung eines Regelstands."""
    hasher = hashlib.sha256()
    with open(pfad, "rb") as datei:
        for block in iter(lambda: datei.read(65536), b""):
            hasher.update(block)
    return hasher.hexdigest()


def lade(pfad: str | os.PathLike[str] | None = None) -> Konfig:
    """Laedt die Konfiguration.

    Ohne Angabe wird ZVG_KONFIG, dann <konfig_dir>/config.toml, dann die
    mitgelieferte Vorlage neben diesem Modul benutzt.
    """
    if pfad is None:
        pfad = os.environ.get("ZVG_KONFIG")
    if pfad is None:
        konfig_dir = Path(os.environ.get("ZVG_KONFIG_DIR", "/config/zvg"))
        kandidat = konfig_dir / "config.toml"
        pfad = kandidat if kandidat.exists() else VORLAGE_KONFIG
    pfad = Path(pfad)
    if not pfad.exists():
        raise KonfigFehler(f"Konfiguration nicht gefunden: {pfad}")
    with open(pfad, "rb") as datei:
        try:
            daten = tomllib.load(datei)
        except tomllib.TOMLDecodeError as fehler:
            raise KonfigFehler(f"{pfad} ist kein gueltiges TOML: {fehler}") from fehler
    return Konfig(daten, pfad)


def _blaetter(baum: dict[str, Any], pfad: str = "") -> Iterator[tuple[str, Any]]:
    """Alle Blattschluessel eines TOML-Baums als Punktpfade."""
    for name, wert in baum.items():
        voll = f"{pfad}.{name}" if pfad else name
        if isinstance(wert, dict):
            yield from _blaetter(wert, voll)
        else:
            yield voll, wert


def fehlende_schluessel(pfad: str | os.PathLike[str]) -> list[tuple[str, Any]]:
    """Schluessel, die die mitgelieferte Fassung kennt und diese Datei nicht.

    Der Anlass ist belegt: config.toml unter /config/zvg wird bei einem
    Update ABSICHTLICH nie ueberschrieben, damit Nutzeraenderungen erhalten
    bleiben. Damit war nach mehreren Fassungen der Deckel auf das
    Hoechstgebot stillschweigend abgeschaltet und die Dossier-Erzeugung
    brach ab - ohne dass irgendwo etwas davon stand.
    """
    ziel = Path(pfad)
    if not ziel.exists() or not VORLAGE_KONFIG.exists():
        return []
    if ziel.resolve() == VORLAGE_KONFIG.resolve():
        return []

    with open(ziel, "rb") as datei:
        vorhanden = dict(_blaetter(tomllib.load(datei)))
    with open(VORLAGE_KONFIG, "rb") as datei:
        mitgeliefert = dict(_blaetter(tomllib.load(datei)))

    return [(name, wert) for name, wert in mitgeliefert.items() if name not in vorhanden]


def _als_toml(wert: Any) -> str:
    """Ein Wert in TOML-Schreibweise. Nur die Formen, die hier vorkommen."""
    if isinstance(wert, bool):
        return "true" if wert else "false"
    if isinstance(wert, (int, float)):
        return repr(wert)
    if isinstance(wert, list):
        return "[" + ", ".join(_als_toml(x) for x in wert) + "]"
    return '"' + str(wert).replace("\\", "\\\\").replace('"', '\\"') + '"'


def ergaenze_fehlende(pfad: str | os.PathLike[str]) -> tuple[list[str], Path | None]:
    """Traegt fehlende Schluessel nach, ohne vorhandene anzutasten.

    Gearbeitet wird auf dem TEXT, nicht auf dem geparsten Baum - sonst
    gingen die Kommentare verloren, und die sind hier die halbe
    Dokumentation. Ein Schluessel wird direkt hinter seine Abschnitts-
    ueberschrift gesetzt; fehlt der ganze Abschnitt, wird er angehaengt.

    Bestehende Werte werden NIE geaendert. Gibt (nachgetragene Pfade,
    Sicherung) zurueck.
    """
    fehlend = fehlende_schluessel(pfad)
    if not fehlend:
        return [], None

    ziel = Path(pfad)
    sicherung = ziel.with_name(f"{ziel.name}.vorher-{date.today().isoformat()}")
    zaehler = 1
    while sicherung.exists():
        sicherung = ziel.with_name(f"{ziel.name}.vorher-{date.today().isoformat()}-{zaehler}")
        zaehler += 1
    shutil.copy2(ziel, sicherung)

    zeilen = ziel.read_text(encoding="utf-8").splitlines()
    vermerk = f"  # nachgetragen {date.today().isoformat()}"

    # Nach Abschnitt gruppieren, damit ein fehlender Abschnitt einmal entsteht.
    nach_abschnitt: dict[str, list[tuple[str, Any]]] = {}
    for voll, wert in fehlend:
        abschnitt, _, name = voll.rpartition(".")
        nach_abschnitt.setdefault(abschnitt, []).append((name, wert))

    nachgetragen: list[str] = []
    angehaengt: list[str] = []

    for abschnitt, eintraege in sorted(nach_abschnitt.items()):
        kopf = f"[{abschnitt}]"
        stelle = next((i for i, z in enumerate(zeilen) if z.strip() == kopf), None)

        if stelle is None and abschnitt:
            angehaengt.append("")
            angehaengt.append(f"# Nachgetragen am {date.today().isoformat()}, weil dieser")
            angehaengt.append("# Abschnitt in der Auslieferung dazugekommen ist.")
            angehaengt.append(kopf)
            for name, wert in eintraege:
                angehaengt.append(f"{name} = {_als_toml(wert)}")
                nachgetragen.append(f"{abschnitt}.{name}")
            continue

        einfuegen = [f"{name} = {_als_toml(wert)}{vermerk}" for name, wert in eintraege]
        for name, _ in eintraege:
            nachgetragen.append(f"{abschnitt}.{name}" if abschnitt else name)
        if stelle is None:                      # Schluessel ohne Abschnitt
            angehaengt.extend([""] + einfuegen)
        else:
            zeilen[stelle + 1:stelle + 1] = einfuegen

    ziel.write_text("\n".join(zeilen + angehaengt) + "\n", encoding="utf-8")

    # Gegenprobe: die Datei muss danach lesbar sein und alles enthalten.
    try:
        with open(ziel, "rb") as datei:
            tomllib.load(datei)
    except tomllib.TOMLDecodeError as fehler:
        shutil.copy2(sicherung, ziel)
        raise KonfigFehler(
            f"Das Nachtragen haette {ziel} unlesbar gemacht ({fehler}). Die bisherige "
            "Fassung wurde wiederhergestellt."
        ) from fehler

    return sorted(nachgetragen), sicherung


def vorlage_erneuern(konfig_dir: str | os.PathLike[str], name: str) -> tuple[Path, Path]:
    """Ersetzt eine Datei im Konfigurationsordner durch die mitgelieferte.

    Die bisherige Fassung wird NICHT weggeworfen, sondern danebengelegt -
    wer eigene Zeilen ergaenzt hatte, findet sie wieder.

    Gibt (neue Datei, Sicherung) zurueck.
    """
    quelle = Path(__file__).with_name(name)
    if not quelle.exists():
        raise KonfigFehler(f"Es gibt keine mitgelieferte Fassung von {name}.")

    ziel_dir = Path(konfig_dir)
    ziel_dir.mkdir(parents=True, exist_ok=True)
    ziel = ziel_dir / name

    sicherung = ziel_dir / f"{name}.vorher-{date.today().isoformat()}"
    if ziel.exists():
        zaehler = 1
        while sicherung.exists():
            sicherung = ziel_dir / f"{name}.vorher-{date.today().isoformat()}-{zaehler}"
            zaehler += 1
        shutil.copy2(ziel, sicherung)
    shutil.copy2(quelle, ziel)
    return ziel, sicherung


def vorlagen_anlegen(konfig_dir: str | os.PathLike[str]) -> list[Path]:
    """Legt config.toml und gemeinden.csv an, falls sie fehlen.

    Paragraph 8: Die Dateien liegen unter /config/zvg/, damit der Nutzer sie mit dem
    File-Editor-Add-on bearbeiten kann und ein Update sie nicht ueberschreibt.
    Vorhandene Dateien werden NIE angefasst.
    """
    ziel_dir = Path(konfig_dir)
    ziel_dir.mkdir(parents=True, exist_ok=True)
    (ziel_dir / "dokumente").mkdir(exist_ok=True)
    angelegt: list[Path] = []
    for vorlage in (VORLAGE_KONFIG, VORLAGE_GEMEINDEN):
        if not vorlage.exists():
            continue
        ziel = ziel_dir / vorlage.name
        if not ziel.exists():
            shutil.copy2(vorlage, ziel)
            angelegt.append(ziel)
    return angelegt
