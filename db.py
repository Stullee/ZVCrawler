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
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterator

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
    erfasst_am  TEXT NOT NULL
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

CREATE TABLE IF NOT EXISTS termin (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    objekt_id     INTEGER NOT NULL REFERENCES objekt(id) ON DELETE CASCADE,
    datum         TEXT,
    uhrzeit       TEXT,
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


def jetzt() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Ablage:
    """Zugriff auf die Datenbank. Absichtlich duenn - kein ORM."""

    def __init__(self, pfad: str | Path) -> None:
        self.pfad = Path(pfad)
        self.pfad.parent.mkdir(parents=True, exist_ok=True)
        self.verbindung = sqlite3.connect(str(self.pfad), check_same_thread=False)
        self.verbindung.row_factory = sqlite3.Row
        self.verbindung.executescript(SCHEMA)
        self._nachruesten()
        self.verbindung.commit()

    #: Spalten, die spaeter dazugekommen sind. CREATE TABLE IF NOT EXISTS
    #: ruehrt eine vorhandene Tabelle nicht an - deshalb hier nachziehen.
    NACHZURUESTEN: tuple[tuple[str, str, str], ...] = (
        ("objekt", "gutachten_gelesen", "INTEGER"),
        ("objekt", "akteneinsicht_am", "TEXT"),
        ("lauf", "roh_felder", "TEXT"),
        ("objekt", "detail_geholt_am", "TEXT"),
        ("objekt", "gutachten_geholt_am", "TEXT"),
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

    def schliessen(self) -> None:
        self.verbindung.close()

    @contextmanager
    def schreiben(self) -> Iterator[sqlite3.Connection]:
        try:
            yield self.verbindung
            self.verbindung.commit()
        except Exception:
            self.verbindung.rollback()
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
        with self.schreiben() as verbindung:
            zeiger = verbindung.execute(
                "INSERT INTO regelstand (datum, datei_hash, aenderung, begruendung, erfasst_am)"
                " VALUES (?,?,?,?,?)",
                (stand.datum, stand.datei_hash, stand.aenderung, stand.begruendung, jetzt()),
            )
        return int(zeiger.lastrowid), True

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

    def bewertung_sichern(self, objekt_id: int, bewertung: Any, regelstand_id: int) -> int:
        """Schreibt eine Bewertung samt Kaskade und legt Ablehnungen ab."""
        with self.schreiben() as verbindung:
            zeiger = verbindung.execute(
                "INSERT INTO bewertung (objekt_id, datum, regelstand_id, status, hoechstgebot,"
                " hoechstgebot_roh, bindende_grenze, gik, rendite, b, b_gerechnet,"
                " sanierungspuffer, sanierungspuffer_quelle, mindestgebot_5_10, grenze_7_10,"
                " sicherheitsleistung, jahreskaltmiete, bodenmiete, vw_obergrenze,"
                " traegt_nicht, kaskade, warnungen, fehlend)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
        return int(zeiger.lastrowid)

    # -- Referenzwerte ------------------------------------------------------

    def marktuntergrenze(self, ort: str | None, objektklasse: str = "") -> tuple[float | None, bool]:
        """Untere Marktmiete fuer einen Ort. Gibt (Wert, ist_belegt) zurueck.

        Fehlt der Ort, ist der Wert None - es wird nichts interpoliert und
        nichts von einem aehnlichen Ort uebernommen (Grundsatz 2).
        """
        if not ort:
            return None, False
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
            return None, False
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
    ) -> int:
        """Legt einen Mietreferenzwert an oder ersetzt ihn.

        ist_belegt trennt gemessene von angenommenen Werten. Ohne diese
        Trennung wird aus einer Schaetzung nach drei Wochen ein Fakt.
        """
        with self.schreiben() as verbindung:
            zeiger = verbindung.execute(
                "INSERT INTO referenz_miete (plz, ort, objektklasse, unterer_rand,"
                " median, oberer_rand, stand, quelle, ist_belegt)"
                " VALUES (?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(ort, objektklasse) DO UPDATE SET"
                "   plz = excluded.plz, unterer_rand = excluded.unterer_rand,"
                "   median = excluded.median, oberer_rand = excluded.oberer_rand,"
                "   stand = excluded.stand, quelle = excluded.quelle,"
                "   ist_belegt = excluded.ist_belegt",
                (plz.strip(), ort.strip(), objektklasse.strip(), unterer_rand, median,
                 oberer_rand, stand.strip(), quelle.strip(), 1 if ist_belegt else 0),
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
                         quelle: str = "", sha256: str = "") -> int:
        with self.schreiben() as verbindung:
            zeiger = verbindung.execute(
                "INSERT INTO dokument (objekt_id, art, pfad, quelle, erfasst_am, sha256)"
                " VALUES (?,?,?,?,?,?)"
                " ON CONFLICT(pfad) DO UPDATE SET"
                "   art = excluded.art, quelle = excluded.quelle,"
                "   erfasst_am = excluded.erfasst_am, sha256 = excluded.sha256",
                (objekt_id, art, pfad, quelle, jetzt(), sha256),
            )
        return int(zeiger.lastrowid)

    # -- Objektmerkmale, die der Nutzer von Hand setzt -----------------------

    def objekt_merkmal(self, objekt_id: int, feld: str, wert: Any,
                       herkunft: str = "handeintrag") -> None:
        """Setzt ein einzelnes Objektfeld von Hand und vermerkt die Herkunft.

        Nur fuer die Felder, die aus der Akteneinsicht stammen - dafuer gibt
        es keinen Kanal ausser dem Nutzer.
        """
        erlaubt = {
            "hausgeld", "ist_miete", "abt_ii", "energieklasse", "abgeschlossen",
            "weg_protokolle_eingesehen", "ruecklage_eingesehen",
            "gutachten_gelesen", "akteneinsicht_am", "instandhaltungsstau",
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
