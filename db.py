"""SQLite-Ablage.

Die Grenze zwischen Tabelle und Datei (Paragraph 7): Wuerde man es je filtern oder
summieren? Dann Tabelle. Wuerde man es lesen? Dann Datei. Die Stammdokumente
des Projekts sind Begruendungen und Vorbehalte - sie bleiben Markdown unter
/config/zvg/dokumente/.

Zwei Felder tragen die halbe Last:
  objekt.quelle_je_feld  - woher jeder einzelne Objektwert stammt
  referenz_*.ist_belegt  - trennt gemessene von angenommenen Referenzwerten
Ohne diese Trennung wird aus einer Schaetzung nach drei Wochen ein Fakt.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

log = logging.getLogger("zvg.db")

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- Eine Fassung des Regelwerks. Jede Bewertung zeigt hierher.
CREATE TABLE IF NOT EXISTS regelstand (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    datum       TEXT NOT NULL,
    datei_hash  TEXT NOT NULL UNIQUE,
    aenderung   TEXT NOT NULL DEFAULT '',
    begruendung TEXT NOT NULL DEFAULT '',
    erfasst_am  TEXT NOT NULL,
    -- Alle Einstellungen flach, als JSON. Nur damit laesst sich beim
    -- naechsten Stand sagen, WELCHE Schwelle sich verschoben hat.
    werte       TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS objekt (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    aktenzeichen  TEXT NOT NULL,
    land          TEXT NOT NULL,
    ort           TEXT,
    plz           TEXT,
    strasse       TEXT,
    objektart     TEXT,
    gericht       TEXT,
    url           TEXT,

    verkehrswert  REAL,
    flaeche       REAL,
    wohnungseigentum INTEGER,       -- 1 ja, 0 nein, NULL unbekannt
    mea           TEXT,
    baujahr       INTEGER,
    sanierungsjahr INTEGER,
    denkmal       INTEGER,
    innenbesichtigung INTEGER,
    -- Wahrheitswert der Trefferliste zur Besichtigung. Bewusst getrennt von
    -- innenbesichtigung: was die Quelle damit meint, ist nicht belegt.
    besichtigung_quelle INTEGER,
    vermietet     INTEGER,
    leerstand     INTEGER,
    abgeschlossen INTEGER,
    energieklasse TEXT,

    ist_miete     REAL,             -- Jahreskaltmiete in EUR
    hausgeld      REAL,             -- EUR je Monat
    bog_instandsetzung REAL,
    vervielfaeltiger REAL,
    instandhaltungsstau INTEGER,
    abt_ii        TEXT,

    weg_protokolle_eingesehen INTEGER,
    ruecklage_eingesehen INTEGER,
    gutachten_gelesen INTEGER,
    akteneinsicht_am TEXT,
    detail_geholt_am TEXT,
    gutachten_geholt_am TEXT,
    aufgehoben    INTEGER,
    einwohner     INTEGER,

    -- Adresse der Detailseite im amtlichen Justizportal. Getrennt von url,
    -- weil beide Quellen ihre eigene Seite haben und beide gebraucht werden.
    portal_url    TEXT,
    portal_geholt_am TEXT,

    zustandstext  TEXT,
    gutachtenzitat TEXT,
    pdf_links     TEXT,             -- JSON-Liste
    quelle_je_feld TEXT NOT NULL DEFAULT '{}',   -- JSON: Feldname -> Herkunft
    erfasst_am    TEXT NOT NULL,
    gesehen_am    TEXT NOT NULL,
    UNIQUE (aktenzeichen, land)
);

CREATE TABLE IF NOT EXISTS bewertung (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    objekt_id     INTEGER NOT NULL REFERENCES objekt(id) ON DELETE CASCADE,
    datum         TEXT NOT NULL,
    regelstand_id INTEGER REFERENCES regelstand(id),
    status        TEXT NOT NULL,
    hoechstgebot  REAL,
    hoechstgebot_roh REAL,
    bindende_grenze TEXT,
    gik           REAL,
    rendite       REAL,
    b             REAL,
    b_gerechnet   REAL,
    sanierungspuffer REAL,
    sanierungspuffer_quelle TEXT,
    mindestgebot_5_10 REAL,
    grenze_7_10   REAL,
    sicherheitsleistung REAL,
    jahreskaltmiete REAL,
    bodenmiete    REAL,
    vw_obergrenze REAL,
    traegt_nicht  INTEGER NOT NULL DEFAULT 1,
    kaskade       TEXT NOT NULL DEFAULT '[]',
    warnungen     TEXT NOT NULL DEFAULT '[]',
    fehlend       TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS ix_bewertung_objekt ON bewertung(objekt_id, datum DESC);
-- Fast jede Abfrage sucht die JUENGSTE Bewertung je Objekt
-- (max(id) GROUP BY objekt_id). Ohne diesen Index liest SQLite dafuer
-- die ganze Tabelle samt der drei breiten JSON-Spalten; gemessen an
-- 292.000 echten Zeilen brauchten die vier Zaehler der Startseite so
-- 7,8 s. Der Index enthaelt nur die zwei schmalen Spalten.
CREATE INDEX IF NOT EXISTS ix_bewertung_neueste ON bewertung(objekt_id, id DESC);

CREATE TABLE IF NOT EXISTS ablehnung (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    objekt_id     INTEGER NOT NULL REFERENCES objekt(id) ON DELETE CASCADE,
    regel         TEXT NOT NULL,
    begruendung   TEXT NOT NULL,
    datum         TEXT NOT NULL,
    regelstand_id INTEGER REFERENCES regelstand(id)
);
CREATE INDEX IF NOT EXISTS ix_ablehnung_regelstand ON ablehnung(regelstand_id);

CREATE TABLE IF NOT EXISTS entscheidung (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    datum         TEXT NOT NULL,
    thema         TEXT NOT NULL,
    entscheidung  TEXT NOT NULL,
    begruendung   TEXT NOT NULL DEFAULT '',
    betroffene_regeln TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS aufgabe (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    objekt_id     INTEGER REFERENCES objekt(id) ON DELETE CASCADE,
    titel         TEXT NOT NULL,
    beschreibung  TEXT NOT NULL DEFAULT '',
    faellig       TEXT,
    status        TEXT NOT NULL DEFAULT 'offen',
    quelle        TEXT NOT NULL DEFAULT '',
    erfasst_am    TEXT NOT NULL,
    erledigt_am   TEXT,
    UNIQUE (objekt_id, titel)
);
CREATE INDEX IF NOT EXISTS ix_aufgabe_faellig ON aufgabe(status, faellig);

-- uhrzeit hat einen Vorgabewert und ist NICHT NULL. In SQLite gelten zwei
-- NULL als verschieden - eine UNIQUE-Bedingung ueber eine NULL-Spalte greift
-- deshalb nie. Belegt: 791 Objekte hatten 5588 Terminzeilen, weil jeder Lauf
-- die gleiche Zeile erneut anlegte.
CREATE TABLE IF NOT EXISTS termin (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    objekt_id     INTEGER NOT NULL REFERENCES objekt(id) ON DELETE CASCADE,
    datum         TEXT,
    uhrzeit       TEXT NOT NULL DEFAULT '',
    gericht       TEXT,
    saal          TEXT,
    art           TEXT,             -- erster Termin, zweiter Termin, Vortermin
    bestaetigt_am TEXT,
    UNIQUE (objekt_id, datum, uhrzeit)
);
CREATE INDEX IF NOT EXISTS ix_termin_datum ON termin(datum);

CREATE TABLE IF NOT EXISTS referenz_miete (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    plz           TEXT,
    ort           TEXT NOT NULL,
    objektklasse  TEXT NOT NULL DEFAULT '',
    unterer_rand  REAL,
    median        REAL,
    oberer_rand   REAL,
    stand         TEXT,
    quelle        TEXT NOT NULL DEFAULT '',
    ist_belegt    INTEGER NOT NULL DEFAULT 0,
    -- 'ort' oder 'land'. Ein Landeswert gilt fuer jeden Ort des Landes,
    -- fuer den kein eigener eingetragen ist. Welche Ebene gegriffen hat,
    -- steht im Befund - sonst waere ein grober Wert nicht von einem
    -- ortsscharfen zu unterscheiden.
    ebene         TEXT NOT NULL DEFAULT 'ort',
    UNIQUE (ort, objektklasse)
);

CREATE TABLE IF NOT EXISTS referenz_hausgeld (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ort           TEXT NOT NULL,
    baujahr_klasse TEXT NOT NULL DEFAULT '',
    eur_je_qm     REAL,
    flaeche       REAL,
    quelle        TEXT NOT NULL DEFAULT '',
    stand         TEXT,
    ist_belegt    INTEGER NOT NULL DEFAULT 0,
    UNIQUE (ort, baujahr_klasse)
);

CREATE TABLE IF NOT EXISTS dokument (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    objekt_id     INTEGER REFERENCES objekt(id) ON DELETE CASCADE,
    art           TEXT NOT NULL,    -- expose, gutachten, dossier, sonstiges
    pfad          TEXT NOT NULL,
    quelle        TEXT NOT NULL DEFAULT '',
    erfasst_am    TEXT NOT NULL,
    sha256        TEXT,
    -- Hat die Datei eine Textebene? Ein reines Bild-PDF laesst sich ohne
    -- Sprachmodell nicht auswerten - das ist der haeufigste Grund fuer eine
    -- Datei, aus der nichts kommt.
    textebene     INTEGER,
    seiten        INTEGER,
    UNIQUE (pfad)
);

-- Auswertung des Gutachtens, Feld fuer Feld mit Fundstelle.
-- Ein Feld ohne Zitat wird gar nicht erst gespeichert.
CREATE TABLE IF NOT EXISTS gutachten_feld (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    objekt_id     INTEGER REFERENCES objekt(id) ON DELETE CASCADE,
    dokument_id   INTEGER REFERENCES dokument(id) ON DELETE CASCADE,
    feld          TEXT NOT NULL,
    wert          TEXT,
    zitat         TEXT NOT NULL,
    seite         INTEGER,
    weg           TEXT NOT NULL DEFAULT '',   -- muster | modell
    zitat_geprueft INTEGER NOT NULL DEFAULT 0,
    erfasst_am    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lauf (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    beginn        TEXT NOT NULL,
    ende          TEXT,
    status        TEXT NOT NULL DEFAULT 'laeuft',   -- laeuft | fertig | fehler
    gesichtet     INTEGER NOT NULL DEFAULT 0,
    neu           INTEGER NOT NULL DEFAULT 0,
    abgelehnt     INTEGER NOT NULL DEFAULT 0,
    handpruefung  INTEGER NOT NULL DEFAULT 0,
    treffer       INTEGER NOT NULL DEFAULT 0,
    dauer         REAL,
    meldung       TEXT NOT NULL DEFAULT '',
    regelstand_id INTEGER REFERENCES regelstand(id),
    roh_felder    TEXT NOT NULL DEFAULT '{}'   -- Diagnose: welche Schluessel die Quelle fuehrt
);
CREATE INDEX IF NOT EXISTS ix_lauf_beginn ON lauf(beginn DESC);
"""


#: Spalte der Tabelle objekt -> Schluessel unter [gutachten.grenzen].
#: Was hier steht, wird beim Start gegen seine Grenzen geprueft.
GRENZSPALTEN: dict[str, str] = {
    "verkehrswert": "verkehrswert",
    "flaeche": "flaeche",
    "ist_miete": "jahresmiete",
    "hausgeld": "hausgeld",
    "bog_instandsetzung": "bog",
    "vervielfaeltiger": "vervielfaeltiger",
    "baujahr": "baujahr",
}


def spaltengrenzen(k: Any) -> dict[str, tuple[float, float]]:
    """Liest die Plausibilitaetsgrenzen aus der Konfiguration.

    Grundsatz 3: kein Schwellenwert im Code. Fehlt eine Grenze, wird die
    Spalte nicht geprueft - geraten wird nichts.
    """
    grenzen: dict[str, tuple[float, float]] = {}
    for spalte, schluessel in GRENZSPALTEN.items():
        werte = k(f"gutachten.grenzen.{schluessel}", None)
        if werte and len(werte) == 2:
            grenzen[spalte] = (float(werte[0]), float(werte[1]))
    return grenzen


def json_feld(roh: Any, ersatz: Any) -> Any:
    """Liest ein JSON-Feld aus der Datenbank. Unlesbar -> Ersatzwert.

    Die Kaskade ist ein schemafreier JSON-Block. Aendert eine spaetere
    Fassung ihren Aufbau, stirbt sonst jedes Dossier ueber alten Zeilen -
    gemessen als HTTP 500 bei beschaedigtem oder veraltetem Inhalt. Eine
    unlesbare Zeile ist ein Grund fuer eine Luecke, nicht fuer einen
    Abbruch (Grundsatz 1).
    """
    if roh in (None, "", b""):
        return ersatz
    try:
        gelesen = json.loads(roh)
    except (json.JSONDecodeError, TypeError, ValueError):
        log.warning("Unlesbares JSON-Feld in der Datenbank: %r", str(roh)[:80])
        return ersatz
    # "null" ist gueltiges JSON, aber kein brauchbarer Wert.
    if gelesen is None or type(gelesen) is not type(ersatz):
        return ersatz
    return gelesen


def jetzt() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Ablage:
    """Zugriff auf die Datenbank. Absichtlich duenn - kein ORM."""

    def __init__(self, pfad: str | Path,
                 grenzen: dict[str, tuple[float, float]] | None = None,
                 wartegrenze_ms: int = 15_000) -> None:
        # Alle je angelegten Verbindungen, damit schliessen() sie erreicht.
        self._alle_verbindungen: list[sqlite3.Connection] = []
        # Die Plausibilitaetsgrenzen kommen aus config.toml (Grundsatz 3).
        # Ohne uebergebene Grenzen wird nur entdoppelt, nicht geprueft - die
        # Ablage erfindet keine Schwellenwerte.
        self.grenzen = dict(grenzen or {})
        self.pfad = Path(pfad)
        self.pfad.parent.mkdir(parents=True, exist_ok=True)

        # EINE VERBINDUNG JE THREAD. Eine geteilte Verbindung war der
        # schwerste Fehler der Codepruefung: die Transaktion gehoert der
        # VERBINDUNG, nicht dem Thread. check_same_thread=False schaltet nur
        # Pythons Warnung ab, nicht das Problem. Der commit() des einen
        # Threads machte die Halbarbeit des anderen dauerhaft, sein
        # rollback() verwarf sie. Gemessen: von 200 Objekten kamen 4 an,
        # dazu "FOREIGN KEY constraint failed" aus einer falschen lastrowid.
        self._oertlich = threading.local()
        # Zusaetzlich eine Schreibsperre. WAL erlaubt einen Schreiber und
        # viele Leser; ohne die Sperre laufen zwei Schreiber in
        # "database is locked" statt sich zu ordnen.
        self._schreibsperre = threading.RLock()
        self._wartegrenze_ms = int(wartegrenze_ms)

        verbindung = self.verbindung
        verbindung.executescript(SCHEMA)
        self._nachruesten()
        self.aufgeraeumt = self._aufraeumen()
        verbindung.commit()

    @property
    def verbindung(self) -> sqlite3.Connection:
        """Die Verbindung DIESES Threads. Wird beim ersten Zugriff angelegt."""
        vorhanden = getattr(self._oertlich, "verbindung", None)
        if vorhanden is None:
            vorhanden = sqlite3.connect(str(self.pfad), check_same_thread=False,
                                        timeout=self._wartegrenze_ms / 1000.0)
            vorhanden.row_factory = sqlite3.Row
            # Fremdschluessel gelten je Verbindung, nicht je Datei.
            vorhanden.execute("PRAGMA foreign_keys = ON")
            vorhanden.execute("PRAGMA journal_mode = WAL")
            vorhanden.execute(f"PRAGMA busy_timeout = {self._wartegrenze_ms}")
            self._oertlich.verbindung = vorhanden
            with self._schreibsperre:
                self._alle_verbindungen.append(vorhanden)
        return vorhanden

    #: Spalten, die spaeter dazugekommen sind. CREATE TABLE IF NOT EXISTS
    #: ruehrt eine vorhandene Tabelle nicht an - deshalb hier nachziehen.
    NACHZURUESTEN: tuple[tuple[str, str, str], ...] = (
        ("objekt", "gutachten_gelesen", "INTEGER"),
        ("objekt", "akteneinsicht_am", "TEXT"),
        ("lauf", "roh_felder", "TEXT"),
        ("objekt", "detail_geholt_am", "TEXT"),
        ("objekt", "gutachten_geholt_am", "TEXT"),
        ("objekt", "besichtigung_quelle", "INTEGER"),
        ("regelstand", "werte", "TEXT"),
        ("dokument", "textebene", "INTEGER"),
        ("dokument", "seiten", "INTEGER"),
        ("referenz_miete", "ebene", "TEXT"),
        ("objekt", "portal_url", "TEXT"),
        ("objekt", "portal_geholt_am", "TEXT"),
    )

    def _nachruesten(self) -> None:
        """Ergaenzt fehlende Spalten in einer aelteren Datenbank."""
        for tabelle, spalte, typ in self.NACHZURUESTEN:
            vorhanden = {
                zeile["name"]
                for zeile in self.verbindung.execute(f"PRAGMA table_info({tabelle})")
            }
            if spalte not in vorhanden:
                self.verbindung.execute(
                    f"ALTER TABLE {tabelle} ADD COLUMN {spalte} {typ}"
                )

    #: Eindeutigkeit, die erst nachtraeglich dazugekommen ist. Der Index laesst
    #: sich erst anlegen, wenn die vorhandenen Doppel weg sind - deshalb hier
    #: und nicht im Schema.
    EINDEUTIG: tuple[tuple[str, str, str, str], ...] = (
        # (Index, Tabelle, Spalten des Index, Gruppierung fuers Entdoppeln)
        ("ux_termin", "termin",
         "objekt_id, datum, ifnull(uhrzeit, '')",
         "objekt_id, datum, ifnull(uhrzeit, '')"),
        # Je Objekt und Tag genau eine Bewertung - unabhaengig vom Regelstand.
        # Wird die Konfiguration an einem Tag mehrfach geaendert, gilt der
        # zuletzt gerechnete Stand; der Verlauf ueber die Tage bleibt.
        ("ux_bewertung_tag", "bewertung", "objekt_id, datum", "objekt_id, datum"),
        # Dasselbe Feld aus derselben Datei steht einmal da, nicht bei jedem
        # erneuten Lesen ein weiteres Mal.
        ("ux_gutachten_feld", "gutachten_feld",
         "objekt_id, feld, ifnull(dokument_id, -1)",
         "objekt_id, feld, ifnull(dokument_id, -1)"),
    )

    def _aufraeumen(self) -> dict[str, int]:
        """Raeumt auf, was frueher doppelt oder unhaltbar hineingeschrieben wurde.

        Laeuft bei jedem Start, ist aber nach dem ersten Mal fast umsonst:
        die eindeutigen Indizes verhindern, dass die Doppel wiederkommen.
        Was hier entfernt wird, wird gezaehlt und im Diagnosebericht genannt -
        eine stille Bereinigung waere eine Aenderung ohne Beleg.
        """
        bilanz: dict[str, int] = {}

        for index, tabelle, spalten, gruppe in self.EINDEUTIG:
            vorhanden = self.verbindung.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (index,)
            ).fetchone()
            if vorhanden:
                continue
            # Von jeder Gruppe bleibt die JUENGSTE Zeile stehen (hoechste id).
            zeiger = self.verbindung.execute(
                f"DELETE FROM {tabelle} WHERE id NOT IN"
                f" (SELECT max(id) FROM {tabelle} GROUP BY {gruppe})"
            )
            if zeiger.rowcount > 0:
                bilanz[f"{tabelle}: Doppel entfernt"] = int(zeiger.rowcount)
            if tabelle == "termin":
                # Erst JETZT auf den leeren Text vereinheitlichen. Vorher
                # scheiterte das an der UNIQUE-Bedingung der alten Tabelle:
                # solange die Doppel dastehen, waeren zwei Zeilen mit ''
                # gleich, zwei mit NULL aber nicht.
                self.verbindung.execute(
                    "UPDATE termin SET uhrzeit = '' WHERE uhrzeit IS NULL")
            self.verbindung.execute(
                f"CREATE UNIQUE INDEX IF NOT EXISTS {index} ON {tabelle}({spalten})"
            )

        # Fruehere Faessungen nannten JEDE geholte Datei "gutachten", ohne
        # je hineingesehen zu haben. Das ist eine Behauptung, keine Angabe -
        # sie wird auf 'ungeprueft' zurueckgesetzt und beim naechsten Lauf
        # anhand des Textes richtig eingeordnet.
        zeiger = self.verbindung.execute(
            "UPDATE dokument SET art = 'ungeprueft' WHERE art = 'gutachten'")
        if zeiger.rowcount > 0:
            bilanz["dokument: pauschale Art zurueckgesetzt"] = int(zeiger.rowcount)

        # Ein Lauf, dessen Prozess hart gestorben ist (SIGKILL, Speichermangel,
        # Containerneustart), bleibt sonst fuer immer auf 'laeuft'. Die
        # Oberflaeche zeigt ihn dauerhaft als laufend an, und der Fehlersensor
        # bleibt aus - ein still gescheiterter Lauf, genau das, was der Sensor
        # verhindern soll.
        zeiger = self.verbindung.execute(
            "UPDATE lauf SET status = 'abgebrochen', ende = ?,"
            "  meldung = CASE WHEN meldung = '' THEN"
            "    'Der Dienst wurde beendet, waehrend dieser Lauf lief.'"
            "    ELSE meldung END"
            " WHERE status = 'laeuft'", (jetzt(),))
        if zeiger.rowcount > 0:
            bilanz["lauf: haengengebliebene Laeufe geschlossen"] = int(zeiger.rowcount)

        bilanz.update(self._unhaltbare_werte())
        if bilanz:
            for was, wie_viele in bilanz.items():
                log.warning("Datenbank aufgeraeumt - %s: %d", was, wie_viele)
        return bilanz

    #: Herkuenfte, gegen die keine Plausibilitaetsgrenze angewandt wird.
    #: Nur wo ein MENSCH den Wert geprueft hat. 'amtlich' steht hier
    #: bewusst nicht mehr: die Zahlen der amtlichen Bekanntmachung werden
    #: mit denselben Suchmustern aus Freitext gezogen wie alle anderen,
    #: und ein Fehlgriff des Musters ist kein geprueftes Wissen.
    VON_HAND = ("handeintrag", "telefonauskunft")

    @staticmethod
    def _von_hand(quelle_je_feld: Any, spalte: str) -> bool:
        try:
            karte = json.loads(quelle_je_feld or "{}")
        except (json.JSONDecodeError, TypeError):
            return False
        return str(karte.get(spalte, "")) in Ablage.VON_HAND

    def _unhaltbare_werte(self) -> dict[str, int]:
        """Setzt Werte ausserhalb der Grenzen auf NULL und vergisst ihre Herkunft.

        Ein Wert ausserhalb der Grenzen ist keine Angabe, sondern eine Luecke -
        und eine Luecke gehoert auf NULL. Belegter Anlass: ein Verkehrswert 0
        aus einem frueheren Stand blieb stehen, weil ein spaeterer Lauf einen
        vorhandenen Wert nie loescht (Grundsatz 4). Daraus wurde ein
        Hoechstgebot von 0 EUR statt eines offenen Feldes.
        """
        bilanz: dict[str, int] = {}
        for spalte, (unten, oben) in sorted(self.grenzen.items()):
            betroffen = [
                int(z["id"]) for z in self.verbindung.execute(
                    f"SELECT id, quelle_je_feld FROM objekt WHERE {spalte} IS NOT NULL"
                    f" AND ({spalte} < ? OR {spalte} > ?)", (unten, oben)
                )
                # Was der Nutzer selbst eingetragen hat, bleibt stehen. Die
                # Grenzen sind fuer die Feldextraktion gedacht: sie fangen
                # ein zu weites Suchmuster ab. Gegen einen Menschen, der die
                # Akte in der Hand hatte, haben sie nichts zu sagen.
                if not self._von_hand(z["quelle_je_feld"], spalte)
            ]
            if not betroffen:
                continue
            platz = ",".join("?" * len(betroffen))
            self.verbindung.execute(
                f"UPDATE objekt SET {spalte} = NULL WHERE id IN ({platz})", betroffen
            )
            # Die Herkunftskarte muss mit - sonst blockiert ein Eintrag ohne
            # Wert spaeter den echten Wert aus einer schwaecheren Quelle.
            for objekt_id in betroffen:
                zeile = self.verbindung.execute(
                    "SELECT quelle_je_feld FROM objekt WHERE id = ?", (objekt_id,)
                ).fetchone()
                karte = json.loads((zeile["quelle_je_feld"] if zeile else "") or "{}")
                if karte.pop(spalte, None) is not None:
                    self.verbindung.execute(
                        "UPDATE objekt SET quelle_je_feld = ? WHERE id = ?",
                        (json.dumps(karte, ensure_ascii=False), objekt_id),
                    )
            bilanz[f"objekt.{spalte}: unhaltbare Werte geleert"] = len(betroffen)
        return bilanz

    def schliessen(self) -> None:
        """Schliesst die Verbindungen ALLER Threads."""
        with self._schreibsperre:
            for verbindung in self._alle_verbindungen:
                try:
                    verbindung.close()
                except sqlite3.Error:
                    pass
            self._alle_verbindungen.clear()
        self._oertlich = threading.local()

    @contextmanager
    def schreiben(self) -> Iterator[sqlite3.Connection]:
        """Ein Schreibvorgang, gegen andere Threads abgesichert.

        Die Sperre wird je Vorgang genommen und sofort wieder freigegeben -
        sie haelt keinen Lauf auf, sie ordnet nur die Schreibzugriffe.
        """
        verbindung = self.verbindung
        with self._schreibsperre:
            try:
                yield verbindung
                verbindung.commit()
            except Exception:
                verbindung.rollback()
                raise

    def alle(self, sql: str, *werte: Any) -> list[sqlite3.Row]:
        return list(self.verbindung.execute(sql, werte))

    def eine(self, sql: str, *werte: Any) -> sqlite3.Row | None:
        return self.verbindung.execute(sql, werte).fetchone()

    def wert(self, sql: str, *werte: Any) -> Any:
        zeile = self.eine(sql, *werte)
        return zeile[0] if zeile else None

    # -- Regelstaende -------------------------------------------------------

    def regelstand_sichern(self, stand: Any) -> tuple[int, bool]:
        """Legt den Regelstand an, falls er neu ist.

        Gibt (id, ist_neu) zurueck. Ein neuer Regelstand entsteht genau dann,
        wenn sich die Pruefsumme von config.toml geaendert hat.
        """
        vorhanden = self.eine("SELECT id FROM regelstand WHERE datei_hash = ?", stand.datei_hash)
        if vorhanden:
            return int(vorhanden["id"]), False

        # Was hat sich gegenueber dem letzten Stand geaendert? Die Begruendung
        # traegt der Nutzer ein und vergisst sie regelmaessig; die Aenderung
        # selbst laesst sich ausrechnen - und genau die braucht man, um zu
        # verstehen, warum Ablehnungen kippen (Paragraph 12).
        aenderung = stand.aenderung or self._aenderung_gegenueber(stand)
        with self.schreiben() as verbindung:
            zeiger = verbindung.execute(
                "INSERT INTO regelstand (datum, datei_hash, aenderung, begruendung,"
                " erfasst_am, werte) VALUES (?,?,?,?,?,?)",
                (stand.datum, stand.datei_hash, aenderung, stand.begruendung, jetzt(),
                 json.dumps(stand.werte, ensure_ascii=False, sort_keys=True, default=str)),
            )
        return int(zeiger.lastrowid), True

    #: Hoechstens so viele geaenderte Schluessel werden ausgeschrieben.
    AENDERUNGEN_MAX = 8

    def _aenderung_gegenueber(self, stand: Any) -> str:
        """Vergleicht die Einstellungen mit denen des letzten Regelstands."""
        if not stand.werte:
            return ""
        vorher = self.eine(
            "SELECT werte FROM regelstand ORDER BY id DESC LIMIT 1")
        if vorher is None:
            return "Erster erfasster Stand"
        try:
            alt = json.loads(vorher["werte"] or "{}")
        except (json.JSONDecodeError, TypeError):
            return ""
        if not alt:
            return ""

        neu = stand.werte
        teile: list[str] = []
        for schluessel in sorted(set(alt) | set(neu)):
            a, b = alt.get(schluessel, "<fehlte>"), neu.get(schluessel, "<entfernt>")
            if a != b:
                teile.append(f"{schluessel}: {a} -> {b}")
        if not teile:
            return "Nur Kommentare oder Reihenfolge geaendert"
        wenn_mehr = (f" und {len(teile) - self.AENDERUNGEN_MAX} weitere"
                     if len(teile) > self.AENDERUNGEN_MAX else "")
        return "; ".join(teile[: self.AENDERUNGEN_MAX]) + wenn_mehr

    def kippende_ablehnungen(self, neuer_regelstand_id: int) -> list[sqlite3.Row]:
        """Ablehnungen aus frueheren Regelstaenden, die jetzt zu pruefen sind.

        Paragraph 12: Aendert sich config.toml, zeigt die Anwendung, welche frueheren
        Ablehnungen dadurch kippen wuerden. Das wurde an einem einzigen Tag
        dreimal gebraucht.
        """
        return self.alle(
            "SELECT a.*, o.aktenzeichen, o.ort, o.land, o.verkehrswert,"
            "       r.datum AS regelstand_datum, r.datei_hash"
            "  FROM ablehnung a"
            "  JOIN objekt o ON o.id = a.objekt_id"
            "  LEFT JOIN regelstand r ON r.id = a.regelstand_id"
            " WHERE a.regelstand_id IS NOT ?"
            " ORDER BY a.datum DESC",
            neuer_regelstand_id,
        )

    # -- Objekte ------------------------------------------------------------

    def objekt_sichern(self, felder: dict[str, Any], quellen: dict[str, str]) -> tuple[int, bool]:
        """Legt ein Objekt an oder ergaenzt es.

        Grundsatz 4: Ein vorhandener belegter Wert wird NICHT durch einen
        schwaecher belegten ueberschrieben. Die Herkunftskarte entscheidet.
        """
        from regeln import Herkunft   # spaet, um Ringbezug zu vermeiden

        az, land = felder["aktenzeichen"], felder["land"]
        vorhanden = self.eine("SELECT * FROM objekt WHERE aktenzeichen = ? AND land = ?", az, land)

        if vorhanden is None:
            spalten = [k for k in felder if k not in ("id",)]
            spalten += ["quelle_je_feld", "erfasst_am", "gesehen_am"]
            werte = [_flach(felder[k]) for k in spalten[:-3]]
            werte += [json.dumps(quellen, ensure_ascii=False), jetzt(), jetzt()]
            platz = ",".join("?" * len(spalten))
            with self.schreiben() as verbindung:
                zeiger = verbindung.execute(
                    f"INSERT INTO objekt ({','.join(spalten)}) VALUES ({platz})", werte
                )
            return int(zeiger.lastrowid), True

        alt_quellen: dict[str, str] = json.loads(vorhanden["quelle_je_feld"] or "{}")
        neu: dict[str, Any] = {}
        for feld, wert in felder.items():
            if feld in ("aktenzeichen", "land") or wert is None:
                continue
            neue_herkunft = quellen.get(feld)
            alte_herkunft = alt_quellen.get(feld)
            if vorhanden[feld] is None or alte_herkunft is None:
                neu[feld] = wert
                if neue_herkunft:
                    alt_quellen[feld] = neue_herkunft
            elif neue_herkunft and _rang(Herkunft, neue_herkunft) >= _rang(Herkunft, alte_herkunft):
                neu[feld] = wert
                alt_quellen[feld] = neue_herkunft

        neu["quelle_je_feld"] = json.dumps(alt_quellen, ensure_ascii=False)
        neu["gesehen_am"] = jetzt()
        satz = ",".join(f"{k} = ?" for k in neu)
        with self.schreiben() as verbindung:
            verbindung.execute(
                f"UPDATE objekt SET {satz} WHERE id = ?",
                [_flach(v) for v in neu.values()] + [vorhanden["id"]],
            )
        return int(vorhanden["id"]), False

    #: Spalten der Bewertung in der Reihenfolge, in der sie geschrieben werden.
    BEWERTUNGSSPALTEN: tuple[str, ...] = (
        "status", "hoechstgebot", "hoechstgebot_roh", "bindende_grenze", "gik",
        "rendite", "b", "b_gerechnet", "sanierungspuffer", "sanierungspuffer_quelle",
        "mindestgebot_5_10", "grenze_7_10", "sicherheitsleistung", "jahreskaltmiete",
        "bodenmiete", "vw_obergrenze", "traegt_nicht", "kaskade", "warnungen", "fehlend",
    )

    def termin_sichern(self, objekt_id: int, datum: str, gericht: str | None = None,
                       uhrzeit: str = "", art: str = "") -> None:
        """Legt einen Termin an, falls er noch nicht da ist.

        uhrzeit ist absichtlich der leere Text und nicht None: ueber eine
        NULL-Spalte greift die UNIQUE-Bedingung in SQLite nicht, und jeder
        Lauf legte dieselbe Zeile erneut an.
        """
        with self.schreiben() as verbindung:
            verbindung.execute(
                "INSERT OR IGNORE INTO termin (objekt_id, datum, uhrzeit, gericht, art)"
                " VALUES (?,?,?,?,?)",
                (objekt_id, datum, uhrzeit or "", gericht, art),
            )
            # Ein spaeter bekannt gewordenes Gericht nachtragen, ohne die
            # Zeile zu verdoppeln.
            if gericht:
                verbindung.execute(
                    "UPDATE termin SET gericht = ? WHERE objekt_id = ? AND datum = ?"
                    " AND ifnull(uhrzeit, '') = ? AND (gericht IS NULL OR gericht = '')",
                    (gericht, objekt_id, datum, uhrzeit or ""),
                )

    def bewertung_sichern(self, objekt_id: int, bewertung: Any, regelstand_id: int) -> int:
        """Schreibt eine Bewertung samt Kaskade und legt Ablehnungen ab.

        Je Objekt, Tag und Regelstand bleibt es bei EINER Zeile: ein zweiter
        Lauf am selben Tag schreibt sie fort, statt eine weitere anzulegen.
        Der Verlauf ueber Tage und ueber Regelstaende bleibt damit erhalten -
        die blosse Wiederholung nicht.
        """
        fortschreiben = ", ".join(
            f"{name} = excluded.{name}"
            for name in ("regelstand_id",) + self.BEWERTUNGSSPALTEN
        )
        with self.schreiben() as verbindung:
            zeiger = verbindung.execute(
                "INSERT INTO bewertung (objekt_id, datum, regelstand_id, status, hoechstgebot,"
                " hoechstgebot_roh, bindende_grenze, gik, rendite, b, b_gerechnet,"
                " sanierungspuffer, sanierungspuffer_quelle, mindestgebot_5_10, grenze_7_10,"
                " sicherheitsleistung, jahreskaltmiete, bodenmiete, vw_obergrenze,"
                " traegt_nicht, kaskade, warnungen, fehlend)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT (objekt_id, datum) DO UPDATE SET "
                + fortschreiben,
                (
                    objekt_id, date.today().isoformat(), regelstand_id, bewertung.status.value,
                    bewertung.hoechstgebot, bewertung.hoechstgebot_roh, bewertung.bindende_grenze,
                    bewertung.gik, bewertung.rendite, bewertung.b, bewertung.b_gerechnet,
                    bewertung.sanierungspuffer, bewertung.sanierungspuffer_quelle,
                    bewertung.mindestgebot_5_10, bewertung.grenze_7_10,
                    bewertung.sicherheitsleistung, bewertung.jahreskaltmiete,
                    bewertung.bodenmiete, bewertung.vw_obergrenze,
                    1 if bewertung.hoechstgebot_traegt_nicht else 0,
                    json.dumps([_befund_dict(f) for f in bewertung.kaskade], ensure_ascii=False),
                    json.dumps(bewertung.warnungen, ensure_ascii=False),
                    json.dumps(bewertung.fehlende_tatsachen, ensure_ascii=False),
                ),
            )
            verbindung.execute("DELETE FROM ablehnung WHERE objekt_id = ?", (objekt_id,))
            for befund in bewertung.kaskade:
                if befund.lehnt_ab:
                    verbindung.execute(
                        "INSERT INTO ablehnung (objekt_id, regel, begruendung, datum, regelstand_id)"
                        " VALUES (?,?,?,?,?)",
                        (objekt_id, befund.regel, befund.begruendung,
                         date.today().isoformat(), regelstand_id),
                    )
        # Beim Fortschreiben zeigt lastrowid nicht auf die geaenderte Zeile.
        zeile = self.eine(
            "SELECT id FROM bewertung WHERE objekt_id = ? AND datum = ?",
            objekt_id, date.today().isoformat(),
        )
        return int(zeile["id"]) if zeile else int(zeiger.lastrowid)

    def bewertungen_ausduennen(self, tage: int) -> int:
        """Verwirft alte Bewertungen, die nichts Neues sagen. Gibt die Zahl zurueck.

        Jeder Lauf schreibt je Objekt EINE Zeile pro Tag. Bei 800 Terminen
        sind das nach einem Jahr 292.000 Zeilen. Gemessen an echten
        Zeileninhalten (die Kaskade allein traegt 3.190 Byte je Zeile):
        1.157 MB Datei, und die vier Zaehler der Startseite brauchen
        zusammen 7,8 s. Die Datenbank waechst also allein durch Wiederholung.

        Was hier NICHT passiert: den Verlauf abschneiden. Aelter als die
        Frist bleibt je Objekt jede Zeile stehen, in der sich STATUS oder
        REGELSTAND gegenueber der Vorzeile geaendert haben - dazu die erste
        Zeile des Objekts und immer die juengste. Damit bleibt jeder
        Uebergang datiert nachvollziehbar ("seit dem 3. Maerz abgelehnt,
        davor Handpruefung"), und verworfen wird nur, was dasselbe noch
        einmal sagt. tage = 0 schaltet das Ausduennen ab.

        Die DATEI wird davon nicht kleiner - SQLite gibt freigewordene
        Seiten nicht ans Dateisystem zurueck, sondern beschreibt sie neu.
        Genau das ist der Zweck: das Wachstum hoert auf. Wer eine bereits
        grosse Datei wirklich schrumpfen will, laesst einmal von Hand
        'VACUUM' darueber laufen - das braucht kurzzeitig den doppelten
        Platz und wird deshalb nicht im Lauf gemacht.
        """
        if tage <= 0:
            return 0
        grenze = (date.today() - timedelta(days=int(tage))).isoformat()
        with self.schreiben() as verbindung:
            zeiger = verbindung.execute(
                "WITH mit_vorzeile AS ("
                "  SELECT id, datum, status, regelstand_id,"
                "         lag(status)        OVER fenster AS vor_status,"
                "         lag(regelstand_id) OVER fenster AS vor_regelstand,"
                "         max(id) OVER (PARTITION BY objekt_id) AS juengste"
                "    FROM bewertung"
                "  WINDOW fenster AS (PARTITION BY objekt_id ORDER BY id)"
                ")"
                " DELETE FROM bewertung WHERE id IN ("
                "  SELECT id FROM mit_vorzeile"
                "   WHERE datum < ?"
                "     AND id <> juengste"
                "     AND vor_status IS NOT NULL"
                "     AND status = vor_status"
                "     AND regelstand_id IS vor_regelstand"
                ")",
                (grenze,),
            )
            # rowcount bleibt bei einem DELETE mit vorangestelltem WITH auf
            # -1; changes() zaehlt dieselbe Anweisung verlaesslich.
            del zeiger
            entfernt = int(verbindung.execute("SELECT changes()").fetchone()[0])
        if entfernt:
            log.info("%d wiederholende Bewertungen aelter als %s verworfen", entfernt, grenze)
        return entfernt

    # -- Referenzwerte ------------------------------------------------------

    def marktuntergrenze(self, ort: str | None, objektklasse: str = "",
                         land: str | None = None) -> tuple[float | None, bool, str]:
        """Untere Marktmiete. Gibt (Wert, ist_belegt, Ebene) zurueck.

        Zwei Ebenen, in dieser Reihenfolge:
          1. ein Wert fuer DIESEN Ort
          2. ein Wert fuer das Bundesland

        Der Landeswert ist keine Schaetzung fuer den Ort und wird auch nicht
        als solche ausgegeben: die Ebene wandert bis in den Befund, und dort
        steht dann "Landeswert, nicht ortsscharf". Ohne die zweite Ebene
        blieb B.9a bei allen 791 Objekten offen, weil niemand 800
        Ortsmietspiegel von Hand eintraegt.

        Ein Wert von einem AEHNLICHEN Ort wird nie uebernommen (Grundsatz 2).
        """
        gefunden = self._referenz_fuer(ort, objektklasse) if ort else None
        if gefunden is None and land:
            gefunden = self._referenz_fuer(f"land:{land}", objektklasse)
            if gefunden is not None:
                return gefunden[0], gefunden[1], "land"
        if gefunden is None:
            return None, False, ""
        return gefunden[0], gefunden[1], "ort"

    def _referenz_fuer(self, ort: str, objektklasse: str = "") -> tuple[float | None, bool] | None:
        if not ort:
            return None
        zeile = self.eine(
            "SELECT unterer_rand, ist_belegt FROM referenz_miete"
            " WHERE lower(ort) = lower(?) AND objektklasse = ?", ort, objektklasse
        )
        if zeile is None and objektklasse:
            zeile = self.eine(
                "SELECT unterer_rand, ist_belegt FROM referenz_miete"
                " WHERE lower(ort) = lower(?) AND objektklasse = ''", ort
            )
        if zeile is None or zeile["unterer_rand"] is None:
            return None
        return float(zeile["unterer_rand"]), bool(zeile["ist_belegt"])

    # -- Laeufe -------------------------------------------------------------

    def lauf_beginnen(self, regelstand_id: int | None = None) -> int:
        with self.schreiben() as verbindung:
            zeiger = verbindung.execute(
                "INSERT INTO lauf (beginn, status, regelstand_id) VALUES (?,?,?)",
                (jetzt(), "laeuft", regelstand_id),
            )
        return int(zeiger.lastrowid)

    def lauf_beenden(self, lauf_id: int, **felder: Any) -> None:
        felder.setdefault("ende", jetzt())
        satz = ",".join(f"{k} = ?" for k in felder)
        with self.schreiben() as verbindung:
            verbindung.execute(
                f"UPDATE lauf SET {satz} WHERE id = ?", list(felder.values()) + [lauf_id]
            )

    def letzter_lauf(self) -> sqlite3.Row | None:
        return self.eine("SELECT * FROM lauf ORDER BY id DESC LIMIT 1")

    # -- Entscheidungen (Paragraph 12) --------------------------------------

    def entscheidung_sichern(
        self, *, thema: str, entscheidung: str, begruendung: str = "",
        betroffene_regeln: str = "", datum: str | None = None,
    ) -> int:
        """Haelt eine Entscheidung des Nutzers fest.

        Entscheidungen sind der Ort, an dem ein Vorbehalt aufgeloest wird -
        etwa B.1. Sie werden nie ueberschrieben, nur ergaenzt.
        """
        with self.schreiben() as verbindung:
            zeiger = verbindung.execute(
                "INSERT INTO entscheidung (datum, thema, entscheidung, begruendung,"
                " betroffene_regeln) VALUES (?,?,?,?,?)",
                (datum or date.today().isoformat(), thema.strip(),
                 entscheidung.strip(), begruendung.strip(), betroffene_regeln.strip()),
            )
        return int(zeiger.lastrowid)

    # -- Referenzwerte -------------------------------------------------------

    def referenz_miete_sichern(
        self, *, ort: str, objektklasse: str = "", unterer_rand: float | None = None,
        median: float | None = None, oberer_rand: float | None = None,
        quelle: str = "", stand: str = "", ist_belegt: bool = False, plz: str = "",
        ebene: str = "ort",
    ) -> int:
        """Legt einen Mietreferenzwert an oder ersetzt ihn.

        ist_belegt trennt gemessene von angenommenen Werten. Ohne diese
        Trennung wird aus einer Schaetzung nach drei Wochen ein Fakt.
        """
        with self.schreiben() as verbindung:
            zeiger = verbindung.execute(
                "INSERT INTO referenz_miete (plz, ort, objektklasse, unterer_rand,"
                " median, oberer_rand, stand, quelle, ist_belegt, ebene)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(ort, objektklasse) DO UPDATE SET"
                "   plz = excluded.plz, unterer_rand = excluded.unterer_rand,"
                "   median = excluded.median, oberer_rand = excluded.oberer_rand,"
                "   stand = excluded.stand, quelle = excluded.quelle,"
                "   ist_belegt = excluded.ist_belegt, ebene = excluded.ebene",
                (plz.strip(), ort.strip(), objektklasse.strip(), unterer_rand, median,
                 oberer_rand, stand.strip(), quelle.strip(), 1 if ist_belegt else 0,
                 ebene or "ort"),
            )
        return int(zeiger.lastrowid)

    def referenz_hausgeld_sichern(
        self, *, ort: str, baujahr_klasse: str = "", eur_je_qm: float | None = None,
        flaeche: float | None = None, quelle: str = "", stand: str = "",
        ist_belegt: bool = False,
    ) -> int:
        with self.schreiben() as verbindung:
            zeiger = verbindung.execute(
                "INSERT INTO referenz_hausgeld (ort, baujahr_klasse, eur_je_qm, flaeche,"
                " quelle, stand, ist_belegt) VALUES (?,?,?,?,?,?,?)"
                " ON CONFLICT(ort, baujahr_klasse) DO UPDATE SET"
                "   eur_je_qm = excluded.eur_je_qm, flaeche = excluded.flaeche,"
                "   quelle = excluded.quelle, stand = excluded.stand,"
                "   ist_belegt = excluded.ist_belegt",
                (ort.strip(), baujahr_klasse.strip(), eur_je_qm, flaeche,
                 quelle.strip(), stand.strip(), 1 if ist_belegt else 0),
            )
        return int(zeiger.lastrowid)

    # -- Dokumente -----------------------------------------------------------

    def dokument_sichern(self, *, pfad: str, art: str, objekt_id: int | None = None,
                         quelle: str = "", sha256: str = "",
                         textebene: bool | None = None, seiten: int | None = None) -> int:
        """Legt ein Dokument an oder schreibt es fort.

        Leere Angaben ueberschreiben nichts: die Art steht oft erst fest,
        wenn der Text gelesen ist, und dann sollen Quelle und Pruefsumme
        aus dem Abruf erhalten bleiben.
        """
        with self.schreiben() as verbindung:
            zeiger = verbindung.execute(
                "INSERT INTO dokument (objekt_id, art, pfad, quelle, erfasst_am, sha256,"
                " textebene, seiten) VALUES (?,?,?,?,?,?,?,?)"
                " ON CONFLICT(pfad) DO UPDATE SET"
                "   art = excluded.art,"
                "   objekt_id = coalesce(excluded.objekt_id, dokument.objekt_id),"
                "   quelle = CASE WHEN excluded.quelle = '' THEN dokument.quelle"
                "                 ELSE excluded.quelle END,"
                "   erfasst_am = excluded.erfasst_am,"
                "   sha256 = CASE WHEN excluded.sha256 = '' THEN dokument.sha256"
                "                 ELSE excluded.sha256 END,"
                "   textebene = coalesce(excluded.textebene, dokument.textebene),"
                "   seiten = coalesce(excluded.seiten, dokument.seiten)",
                (objekt_id, art, pfad, quelle, jetzt(), sha256,
                 None if textebene is None else int(textebene), seiten),
            )
        zeile = self.eine("SELECT id FROM dokument WHERE pfad = ?", pfad)
        return int(zeile["id"]) if zeile else int(zeiger.lastrowid)

    # -- Objektmerkmale, die der Nutzer von Hand setzt -----------------------

    def objekt_merkmal(self, objekt_id: int, feld: str, wert: Any,
                       herkunft: str = "handeintrag") -> None:
        """Setzt ein einzelnes Objektfeld von Hand und vermerkt die Herkunft.

        Nur fuer die Felder, die aus der Akteneinsicht stammen - dafuer gibt
        es keinen Kanal ausser dem Nutzer.
        """
        # Die vier hinteren sind dazugekommen, weil ein per Suchmuster
        # verfehlter Wert sonst unerreichbar war. Belegt: ein Portaltext
        # nannte "Verkehrswert: 12.500 EUR fuer den Miteigentumsanteil;
        # festgesetzter Verkehrswert 125.000 EUR fuer das Gesamtobjekt" -
        # das Muster nahm den ersten Treffer, und der Wert liess sich
        # danach durch nichts mehr berichtigen.
        erlaubt = {
            "hausgeld", "ist_miete", "abt_ii", "energieklasse", "abgeschlossen",
            "weg_protokolle_eingesehen", "ruecklage_eingesehen",
            "gutachten_gelesen", "akteneinsicht_am", "instandhaltungsstau",
            "verkehrswert", "flaeche", "baujahr", "aufgehoben",
        }
        if feld not in erlaubt:
            raise ValueError(f"Feld {feld!r} darf nicht von Hand gesetzt werden.")
        zeile = self.eine("SELECT quelle_je_feld FROM objekt WHERE id = ?", objekt_id)
        if zeile is None:
            raise ValueError(f"Kein Objekt mit der Nummer {objekt_id}.")
        quellen = json.loads(zeile["quelle_je_feld"] or "{}")
        if wert is None:
            quellen.pop(feld, None)
        else:
            quellen[feld] = herkunft
        with self.schreiben() as verbindung:
            verbindung.execute(
                f"UPDATE objekt SET {feld} = ?, quelle_je_feld = ?, gesehen_am = ?"
                " WHERE id = ?",
                (_flach(wert), json.dumps(quellen, ensure_ascii=False), jetzt(), objekt_id),
            )


def _flach(wert: Any) -> Any:
    """Macht Listen und Wahrheitswerte SQLite-tauglich."""
    if isinstance(wert, bool):
        return 1 if wert else 0
    if isinstance(wert, (list, dict, tuple)):
        return json.dumps(wert, ensure_ascii=False)
    return wert


def _rang(Herkunft: Any, name: str) -> int:
    try:
        return Herkunft(name).rang
    except ValueError:
        return 0


def _befund_dict(befund: Any) -> dict[str, Any]:
    return {
        "regel": befund.regel,
        "titel": befund.titel,
        "ergebnis": befund.ergebnis.value,
        "zeichen": befund.ergebnis.zeichen,
        "begruendung": befund.begruendung,
        "modus": befund.modus,
        "fehlend": list(befund.fehlend),
    }
