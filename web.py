"""Die Oberflaeche.

Serverseitig gerendertes HTML, <details> statt JavaScript, wo es geht.
Kein Framework, kein Bauschritt, keine Schriftarten aus dem Netz.

Ingress setzt den Header X-Ingress-Path. ALLE Links und Formularziele
werden relativ dazu gebaut - sonst zeigt das Panel in der Seitenleiste
ins Leere. Ausserhalb von Home Assistant ist der Praefix leer und die
Anwendung laeuft unveraendert unter http://<host>:8099/.
"""

from __future__ import annotations

import html
import json
import logging
import threading
import traceback
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import aufgaben
import stil
from db import Ablage, json_feld
from git_ablage import GitAblage
from konfig import Konfig, KonfigFehler

log = logging.getLogger("zvg.web")

LEER = '<span class="leer">&ndash;</span>'
MERKSATZ = "Kein Gebot ohne Akteneinsicht."
MERKSATZ_LANG = (
    "Hausgeld, Abteilung II und die WEG-Protokolle stehen ausschliesslich im "
    "Verkehrswertgutachten, das meist nur vor Ort beim Amtsgericht einzusehen ist. "
    "Diese Anwendung rechnet und sammelt - sie entscheidet nichts."
)

REITER: tuple[tuple[str, str], ...] = (
    ("", "Ranking"),
    ("handpruefung", "Handpruefung"),
    ("aufgaben", "Aufgaben"),
    ("abdeckung", "Abdeckung"),
    ("referenzwerte", "Referenzwerte"),
    ("regeln", "Regeln"),
    ("laeufe", "Laeufe"),
)


# ---------------------------------------------------------------------------
#  Kleine Helfer fuer die Ausgabe
# ---------------------------------------------------------------------------


def e(wert: Any) -> str:
    """Maskiert einen Wert fuer HTML."""
    return html.escape("" if wert is None else str(wert), quote=True)


def euro(wert: Any, nachkomma: int = 0) -> str:
    """Betrag in deutscher Schreibweise. None wird zu einem Gedankenstrich -
    niemals zu einer Null. Eine fehlende Zahl ist keine Null."""
    if wert is None:
        return LEER
    text = f"{float(wert):,.{nachkomma}f}"
    text = text.replace(",", " ").replace(".", ",").replace(" ", ".")
    return f"{text}&nbsp;€"


def zahl(wert: Any, nachkomma: int = 2, einheit: str = "") -> str:
    if wert is None:
        return LEER
    text = f"{float(wert):,.{nachkomma}f}".replace(",", " ").replace(".", ",").replace(" ", ".")
    return f"{text}{'&nbsp;' + e(einheit) if einheit else ''}"


def prozent(wert: Any, nachkomma: int = 1) -> str:
    if wert is None:
        return LEER
    return f"{float(wert) * 100:.{nachkomma}f}".replace(".", ",") + "&nbsp;%"


def gebotsleiste(mindestgebot: float | None, hoechstgebot: float | None,
                 verkehrswert: float | None) -> str:
    """Bauteil 1: die Spanne zwischen 5/10-Grenze und Hoechstgebot.

    Liegt das Hoechstgebot links vom Mindestgebot, wird die Spanne
    schraffiert - dann gibt es im ersten Termin kein zulaessiges Gebot.
    Das ist die Rangbegruendung ohne eine gelesene Zahl.
    """
    if verkehrswert and hoechstgebot is None:
        # Nicht dasselbe wie ein fehlender Verkehrswert: hier IST gerechnet
        # worden, und das Ergebnis lautet, dass kein Gebot moeglich ist.
        return ('<div class="leer">Kein Gebot möglich – Sanierungspuffer und '
                'Hausgeldvorrecht übersteigen allein schon die Kassengrenze.</div>')
    if not verkehrswert or mindestgebot is None or hoechstgebot is None:
        return '<div class="leer">Gebotsspanne nicht berechenbar – Verkehrswert fehlt.</div>'

    skala = max(float(verkehrswert), float(hoechstgebot)) * 1.05 or 1.0
    boden_p = min(100.0, mindestgebot / skala * 100)
    hoechst_p = min(100.0, max(0.0, hoechstgebot / skala * 100))
    unmoeglich = hoechstgebot < mindestgebot

    return (
        f'<div class="gebotsleiste{" unmoeglich" if unmoeglich else ""}" '
        f'style="--boden:{boden_p:.2f}%;--hoechst:{hoechst_p:.2f}%">'
        f'<div class="bahn"><div class="spanne"></div>'
        f'<div class="marke-boden"></div><div class="marke-hoechst"></div></div>'
        f'<div class="beschriftung">'
        f'<span>5/10&nbsp;=&nbsp;{euro(mindestgebot)}</span>'
        f'<span>Höchstgebot&nbsp;{euro(hoechstgebot)}</span></div>'
        + ('<div class="stempel-hinweis">Höchstgebot liegt unter der 5/10-Grenze – '
           'im ersten Termin ist kein Gebot zuschlagsfähig (§&nbsp;85a ZVG).</div>'
           if unmoeglich else "")
        + "</div>"
    )


def stempel(hoechstgebot: float | None, traegt_nicht: bool,
            verkehrswert: float | None = None) -> str:
    """Bauteil 2: der Hoechstgebot-Stempel.

    Gestrichelt und ocker, solange Hausgeld und Ist-Miete nicht belegt sind.
    Durchgezogen erst, wenn die Zahl traegt.

    Ohne Verkehrswert steht dort "offen" - da wurde nicht gerechnet. Mit
    Verkehrswert, aber ohne moegliches Gebot, steht "kein Gebot" - da wurde
    gerechnet, und das Ergebnis ist ein Nein.
    """
    klasse = "stempel traegt-nicht" if traegt_nicht else "stempel"
    if hoechstgebot is not None:
        inhalt = euro(hoechstgebot)
    elif verkehrswert:
        inhalt = "kein Gebot"
    else:
        inhalt = "offen"
    hinweis = (
        '<div class="stempel-hinweis">Trägt noch nicht: Hausgeld und Ist-Miete '
        "sind nicht belegt. Nach der Akteneinsicht von Hand eintragen.</div>"
        if traegt_nicht else ""
    )
    return f'<span class="{klasse}">{inhalt}</span>{hinweis}'


#: Die Tatsachen, die die Belegleiste fuehrt. erheblich = entscheidungserheblich.
BELEGFELDER: tuple[tuple[str, str, bool], ...] = (
    ("verkehrswert", "Verkehrswert", False),
    ("flaeche", "Wohnfläche", False),
    ("ist_miete", "Ist-Miete", True),
    ("hausgeld", "Hausgeld", True),
    ("abt_ii", "Abteilung II", True),
    ("weg_protokolle_eingesehen", "WEG-Protokolle", True),
    ("energieklasse", "Energieklasse", False),
    ("baujahr", "Baujahr", False),
    ("denkmal", "Denkmalschutz", False),
    ("innenbesichtigung", "Innenbesichtigung", False),
    ("abgeschlossen", "Abgeschlossenheit", True),
    ("einwohner", "Einwohnerzahl", False),
)


def belegleiste(objekt: Any) -> str:
    """Bauteil 3: je erforderlicher Tatsache ein Feld.

    gruen belegt, gestrichelt offen, rot entscheidungserheblich und offen.
    """
    stuecke = []
    for feld, beschriftung, erheblich in BELEGFELDER:
        vorhanden = _hat(objekt, feld)
        if vorhanden:
            klasse = "beleg"
        elif erheblich:
            klasse = "beleg erheblich"
        else:
            klasse = "beleg offen"
        stuecke.append(f'<span class="{klasse}">{e(beschriftung)}</span>')
    return '<div class="belegleiste">' + "".join(stuecke) + "</div>"


def _hat(zeile: Any, feld: str) -> bool:
    try:
        return zeile[feld] is not None
    except (KeyError, IndexError, TypeError):
        return False


# ---------------------------------------------------------------------------
#  Seitengeruest
# ---------------------------------------------------------------------------


class Seite:
    """Baut eine vollstaendige HTML-Seite mit Ingress-tauglichen Links."""

    def __init__(self, praefix: str, aktiv: str = "", meldung: str | None = None) -> None:
        self.praefix = praefix.rstrip("/")
        self.aktiv = aktiv
        self.meldung = meldung

    def url(self, pfad: str = "") -> str:
        """Ein Link, relativ zum Ingress-Praefix."""
        pfad = pfad.lstrip("/")
        return f"{self.praefix}/{pfad}" if self.praefix else f"/{pfad}"

    def rahmen(self, titel: str, inhalt: str, *, unterzeile: str = "") -> bytes:
        stuecke = []
        for pfad, name in REITER:
            aktuell = ' aria-current="page"' if pfad == self.aktiv else ""
            stuecke.append(f'<a href="{e(self.url(pfad))}"{aktuell}>{e(name)}</a>')
        reiter = "".join(stuecke)
        return f"""<!doctype html>
<html lang="de"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(titel)} · ZVG-Assistent</title>
<style>{stil.CSS}</style>
</head><body>
<header class="kopf"><div class="kopf-innen">
  <div class="marke">ZVG-Assistent<span>rechnet und sammelt – entscheidet nichts</span></div>
  <nav class="reiter">{reiter}</nav>
</div></header>
<main class="rahmen">
  <h1>{e(titel)}</h1>
  {f'<p class="unterzeile">{e(unterzeile)}</p>' if unterzeile else ''}
  {f'<div class="meldung">{e(self.meldung)}</div>' if self.meldung else ''}
  <div class="merksatz"><strong>{e(MERKSATZ)}</strong>{e(MERKSATZ_LANG)}</div>
  {inhalt}
  <footer class="fuss">
    Alle Angaben ohne Gewähr. Diese Anwendung ersetzt weder die Akteneinsicht
    noch eine Rechts- oder Steuerberatung. Sie liest öffentliche Termine,
    rechnet – und sagt auf jeder Seite, dass ohne Akteneinsicht nicht geboten wird.
  </footer>
</main></body></html>""".encode("utf-8")


# ---------------------------------------------------------------------------
#  Ansichten
# ---------------------------------------------------------------------------


class Ansichten:
    def __init__(self, k: Konfig, ablage: Ablage, lauf_starten: Callable[[], None] | None = None) -> None:
        self.k = k
        self.ablage = ablage
        self.lauf_starten = lauf_starten
        self.git = GitAblage(k)

    # -- gemeinsame Abfragen -------------------------------------------------

    def _aktuelle(self, status: str | None = None, grenze: int = 200) -> list[Any]:
        """Objekte mit ihrer JEWEILS JUENGSTEN Bewertung."""
        bedingung = "AND b.status = ?" if status else ""
        werte = (status,) if status else ()
        return self.ablage.alle(
            "SELECT o.*, b.status, b.hoechstgebot, b.hoechstgebot_roh, b.bindende_grenze,"
            "       b.gik, b.rendite, b.b, b.b_gerechnet, b.sanierungspuffer,"
            "       b.sanierungspuffer_quelle, b.mindestgebot_5_10, b.grenze_7_10,"
            "       b.sicherheitsleistung, b.jahreskaltmiete, b.bodenmiete,"
            "       b.vw_obergrenze, b.traegt_nicht, b.kaskade, b.warnungen, b.fehlend,"
            "       b.datum AS bewertet_am, b.regelstand_id"
            "  FROM objekt o JOIN bewertung b ON b.objekt_id = o.id"
            " WHERE b.id = (SELECT max(id) FROM bewertung WHERE objekt_id = o.id)"
            f"       {bedingung}"
            " ORDER BY CASE b.status WHEN 'treffer' THEN 0 WHEN 'beobachten' THEN 1"
            "          WHEN 'unvollstaendig' THEN 2 ELSE 3 END,"
            "          b.hoechstgebot DESC NULLS LAST"
            f" LIMIT {int(grenze)}",
            *werte,
        )

    # -- Ranking -------------------------------------------------------------

    def ranking(self, seite: Seite) -> bytes:
        zeilen = self._aktuelle()
        lauf = self.ablage.letzter_lauf()

        # EINE Abfrage fuer alle vier Zaehler. Vorher lief je Status eine
        # eigene, und jede davon rechnete die Untersuchung "juengste Bewertung
        # je Objekt" fuer die ganze Tabelle neu. Gemessen an 292.000 echten
        # Zeilen: 1,9 s je Zaehler, 7,8 s fuer die Startseite.
        gezaehlt = {
            zeile["status"]: int(zeile["anzahl"])
            for zeile in self.ablage.alle(
                "SELECT b.status AS status, count(*) AS anzahl FROM bewertung b"
                "  JOIN (SELECT max(id) AS id FROM bewertung GROUP BY objekt_id) j"
                "    ON j.id = b.id"
                " GROUP BY b.status"
            )
        }
        kennzahlen = {
            name: gezaehlt.get(name, 0)
            for name in ("treffer", "beobachten", "unvollstaendig", "abgelehnt")
        }

        karten = "".join(
            f'<div class="karte kennzahl"><span class="zahl">{wert}</span>'
            f'<span class="name">{e(name)}</span></div>'
            for name, wert in (
                ("Treffer", kennzahlen["treffer"]),
                ("Beobachten", kennzahlen["beobachten"]),
                ("Handprüfung", kennzahlen["unvollstaendig"]),
                ("Abgelehnt", kennzahlen["abgelehnt"]),
            )
        )

        knopf = (
            f'<form method="post" action="{e(seite.url("lauf"))}" style="display:inline">'
            f'<button class="knopf stark" type="submit">Suchlauf jetzt starten</button></form>'
        )
        lauf_text = (
            f"Letzter Lauf {e(lauf['beginn'])}, Status {e(lauf['status'])}, "
            f"{lauf['gesichtet']} gesichtet."
            if lauf else "Es gab noch keinen Lauf."
        )

        if not zeilen:
            tabelle = ('<div class="karte"><p class="leer">Noch keine Objekte erfasst. '
                       "Ein Suchlauf füllt diese Liste.</p></div>")
        else:
            rumpf = "".join(self._ranking_zeile(seite, z) for z in zeilen)
            tabelle = f"""<div class="tabellenrahmen"><table>
<thead><tr>
  <th>Aktenzeichen</th><th>Ort</th><th>Land</th>
  <th class="zahl">Verkehrswert</th><th class="zahl">Höchstgebot</th>
  <th>Gebotsspanne</th><th>Bindend</th><th>Status</th>
</tr></thead><tbody>{rumpf}</tbody></table></div>"""

        return seite.rahmen(
            "Ranking",
            f'<div class="raster vier">{karten}</div>'
            f'<div class="karte"><p style="margin:0 0 9px">{lauf_text}</p>{knopf}</div>'
            + tabelle,
            unterzeile="Sortiert nach Status und Höchstgebot. Keine Note, kein Score – "
                       "eine Reihenfolge nach dem, was gerechnet werden konnte.",
        )

    def _ranking_zeile(self, seite: Seite, z: Any) -> str:
        ziel = e(seite.url("objekt/" + str(z["id"])))
        traegt_nicht = bool(z["traegt_nicht"])
        stempel_klasse = "stempel traegt-nicht" if traegt_nicht else "stempel"
        # "offen" heisst: nicht gerechnet. "kein Gebot" heisst: gerechnet,
        # und mit dieser Kasse geht hier nichts.
        if z["hoechstgebot"] is not None:
            hg = euro(z["hoechstgebot"])
        elif z["verkehrswert"]:
            hg = "kein Gebot"
        else:
            hg = "offen"
        return (
            f'<tr><td><a href="{ziel}">'
            f'<strong>{e(z["aktenzeichen"])}</strong></a></td>'
            f'<td>{e(z["ort"] or "–")}</td><td>{e(z["land"])}</td>'
            f'<td class="zahl">{euro(z["verkehrswert"])}</td>'
            f'<td class="zahl"><span class="{stempel_klasse}" '
            f'style="font-size:13px;padding:2px 8px">{hg}</span></td>'
            f'<td style="min-width:190px">'
            f'{gebotsleiste(z["mindestgebot_5_10"], z["hoechstgebot"], z["verkehrswert"])}</td>'
            f'<td>{e(z["bindende_grenze"] or "–")}</td>'
            f'<td><span class="marker {e(z["status"])}">{e(z["status"])}</span></td></tr>'
        )

    # -- Objekt --------------------------------------------------------------

    def objekt(self, seite: Seite, objekt_id: int) -> bytes:
        z = self.ablage.eine(
            "SELECT o.*, b.* FROM objekt o"
            "  LEFT JOIN bewertung b ON b.id ="
            "    (SELECT max(id) FROM bewertung WHERE objekt_id = o.id)"
            " WHERE o.id = ?", objekt_id
        )
        if z is None:
            return seite.rahmen("Nicht gefunden", '<div class="karte">Kein Objekt mit dieser Nummer.</div>')

        quellen = json_feld(z["quelle_je_feld"], {})
        kaskade = json_feld(z["kaskade"], [])
        warnungen = json_feld(z["warnungen"], [])
        fehlend = json_feld(z["fehlend"], [])

        kopf = f"""<div class="karte">
  <div class="raster zwei">
    <div>
      <h3 style="margin-top:0">Höchstgebot</h3>
      {stempel(z["hoechstgebot"], bool(z["traegt_nicht"]), z["verkehrswert"])}
      <p style="font-size:13px;color:var(--tinte-leise);margin:8px 0 0">
        Bindende Grenze: <strong>{e(z["bindende_grenze"] or "–")}</strong> ·
        ungestuft {euro(z["hoechstgebot_roh"])} ·
        Gebotsschritt {euro(self.k("kasse.gebotsschritt"))}</p>
    </div>
    <div>
      <h3 style="margin-top:0">Gebotsspanne</h3>
      {gebotsleiste(z["mindestgebot_5_10"], z["hoechstgebot"], z["verkehrswert"])}
      <p style="font-size:13px;color:var(--tinte-leise);margin:8px 0 0">
        7/10-Grenze {euro(z["grenze_7_10"])} · Sicherheitsleistung {euro(z["sicherheitsleistung"])}</p>
    </div>
  </div>
  <h3>Belegstatus</h3>
  {belegleiste(z)}
</div>"""

        warnkasten = "".join(
            f'<div class="warnung-kasten">{e(w)}</div>' for w in warnungen
        )

        felder = self._felder_tabelle(z, quellen)
        rechnung = self._rechnung(z)
        regeln_html = self._kaskade(kaskade)
        offen = (
            '<div class="karte"><h3 style="margin-top:0">Was fehlt</h3><ul>'
            + "".join(f"<li>{e(x)}</li>" for x in fehlend) + "</ul></div>"
        ) if fehlend else ""

        zitat = (
            f'<div class="karte"><h3 style="margin-top:0">Wörtliches Gutachtenzitat</h3>'
            f'<div class="zitat">{e(z["gutachtenzitat"])}</div></div>'
            if z["gutachtenzitat"] else ""
        )

        ziel_dossier = e(seite.url("dossier/" + str(objekt_id)))
        ziel_kontext = e(seite.url("kontext/" + str(objekt_id)))
        knoepfe = (
            f'<div class="karte">'
            f'<a class="knopf stark" href="{ziel_dossier}">Dossier erzeugen</a> '
            f'<a class="knopf" href="{ziel_kontext}">Kontext-Ausgabe</a>'
            + (f' <a class="knopf" href="{e(z["url"])}" rel="noopener">Quelle öffnen</a>'
               if z["url"] and str(z["url"]).startswith("http") else "")
            + f'<form method="post" action="{e(seite.url(f"dossier/{objekt_id}/ablegen"))}" '
              'style="display:inline;margin-left:6px">'
              '<button class="knopf" type="submit">Dossier nach /share/zvg ablegen</button></form>'
            + "</div>"
        )

        akteneinsicht = self._akteneinsicht_formular(seite, objekt_id, z)

        return seite.rahmen(
            f'{z["aktenzeichen"]} · {z["ort"] or "?"}',
            warnkasten + kopf + knoepfe + akteneinsicht + felder + rechnung
            + regeln_html + offen + zitat,
            unterzeile=f'{z["land"]} · Status {z["status"] or "–"} · '
                       f'bewertet am {z["datum"] or "–"} · Regelstand {z["regelstand_id"] or "–"}',
        )

    def _akteneinsicht_formular(self, seite: Seite, objekt_id: int, z: Any) -> str:
        """Die Felder, die aus keinem Kanal kommen - nur aus der Akteneinsicht.

        Hausgeld, Abteilung II und die WEG-Protokolle stehen ausschliesslich
        im Verkehrswertgutachten. Hier werden sie nach der Einsicht von Hand
        nachgetragen; danach wird das Objekt neu gerechnet.
        """
        def wahl(feld: str) -> str:
            wert = z[feld] if feld in z.keys() else None
            return "unbekannt" if wert is None else ("ja" if wert else "nein")

        def text(feld: str) -> str:
            wert = z[feld] if feld in z.keys() else None
            return "" if wert is None else str(wert)

        ziel = e(seite.url(f"objekt/{objekt_id}/merkmal"))
        return f"""<details><summary>Nach der Akteneinsicht eintragen</summary>
<form class="reihe" method="post" action="{ziel}" style="margin-top:12px">
  {feld_html("hausgeld", "Hausgeld €/Monat", wert=text("hausgeld"), breite="130px")}
  {feld_html("ist_miete", "Ist-Miete €/Jahr", wert=text("ist_miete"), breite="130px")}
  {feld_html("energieklasse", "Energieklasse", wert=text("energieklasse"), breite="110px")}
  {feld_html("abt_ii", "Abteilung II", wert=text("abt_ii"), breite="240px")}
  {feld_html("abgeschlossen", "Abgeschlossen", auswahl=("unbekannt", "ja", "nein"),
             wert=wahl("abgeschlossen"))}
  {feld_html("weg_protokolle_eingesehen", "WEG-Protokolle",
             auswahl=("unbekannt", "ja", "nein"), wert=wahl("weg_protokolle_eingesehen"))}
  {feld_html("ruecklage_eingesehen", "Rücklage", auswahl=("unbekannt", "ja", "nein"),
             wert=wahl("ruecklage_eingesehen"))}
  {feld_html("instandhaltungsstau", "Instandhaltungsstau",
             auswahl=("unbekannt", "ja", "nein"), wert=wahl("instandhaltungsstau"))}
  {feld_html("gutachten_gelesen", "Gutachten gelesen",
             auswahl=("unbekannt", "ja", "nein"), wert=wahl("gutachten_gelesen"))}
  {feld_html("akteneinsicht_am", "Akteneinsicht am", wert=text("akteneinsicht_am"),
             breite="140px")}
  <button class="knopf stark" type="submit">Übernehmen und neu rechnen</button>
</form>
<p style="font-size:13px;color:var(--tinte-leise);margin:10px 0 0">
Diese Felder stehen in keinem Kanal – sie kommen aus dem Verkehrswertgutachten
oder vom Verwalter. Was hier eingetragen wird, gilt als <strong>Handeintrag</strong>
und schlägt jede Schätzung. Ein leeres Feld löscht den Wert; <em>unbekannt</em>
setzt ihn auf offen zurück.</p></details>

<details><summary>Einen falsch gelesenen Wert berichtigen</summary>
<form class="reihe" method="post" action="{ziel}" style="margin-top:12px">
  {feld_html("verkehrswert", "Verkehrswert €", wert=text("verkehrswert"), breite="130px")}
  {feld_html("flaeche", "Wohnfläche m²", wert=text("flaeche"), breite="120px")}
  {feld_html("baujahr", "Baujahr", wert=text("baujahr"), breite="100px")}
  {feld_html("aufgehoben", "Termin aufgehoben", auswahl=("unbekannt", "ja", "nein"),
             wert=wahl("aufgehoben"))}
  <button class="knopf" type="submit">Berichtigen und neu rechnen</button>
</form>
<p style="font-size:13px;color:var(--tinte-leise);margin:10px 0 0">
Diese vier Werte liest die Anwendung mit Suchmustern aus fremdem Text. Greift
ein Muster daneben, war der Wert bisher <strong>nicht mehr korrigierbar</strong> –
ein belegter Wert wird nie durch einen schwächer belegten ersetzt. Ein
Handeintrag steht über allem und ist der Weg zurück.</p></details>"""

    def _felder_tabelle(self, z: Any, quellen: dict[str, str]) -> str:
        """Alle Felder mit Quellenangabe. Jede Zahl trägt ihre Herkunft."""
        zeilen = []
        anzeige: tuple[tuple[str, str, Callable[[Any], str]], ...] = (
            ("verkehrswert", "Verkehrswert", lambda v: euro(v)),
            ("flaeche", "Wohnfläche", lambda v: zahl(v, 2, "m²")),
            ("objektart", "Objektart", lambda v: e(v)),
            ("wohnungseigentum", "Wohnungseigentum", _ja_nein),
            ("mea", "Miteigentumsanteil", lambda v: e(v)),
            ("baujahr", "Baujahr", lambda v: e(v)),
            ("sanierungsjahr", "Sanierung", lambda v: e(v)),
            ("denkmal", "Denkmalschutz", _ja_nein),
            ("innenbesichtigung", "Innenbesichtigung", _ja_nein),
            ("besichtigung_quelle", "Besichtigung laut Trefferliste", _ja_nein),
            ("vermietet", "Vermietet", _ja_nein),
            ("energieklasse", "Energieeffizienzklasse", lambda v: e(v)),
            ("ist_miete", "Ist-Miete (Jahr)", lambda v: euro(v)),
            ("hausgeld", "Hausgeld (Monat)", lambda v: euro(v, 2)),
            ("bog_instandsetzung", "boG Instandsetzung", lambda v: euro(v)),
            ("vervielfaeltiger", "Rohertragsvervielfältiger", lambda v: zahl(v, 2)),
            ("abt_ii", "Abteilung II", lambda v: e(v)),
            ("einwohner", "Einwohner", lambda v: zahl(v, 0)),
            ("gericht", "Gericht", lambda v: e(v)),
        )
        for feld, beschriftung, formatierer in anzeige:
            wert = z[feld] if feld in z.keys() else None
            herkunft = quellen.get(feld)
            if herkunft in ("vorlage_ungeprueft", "geschaetzt"):
                quelle_html = f'<span class="quelle ungeprueft">{e(herkunft)} – nicht belegt</span>'
            elif herkunft:
                quelle_html = f'<span class="quelle">{e(herkunft)}</span>'
            else:
                quelle_html = '<span class="quelle leer">keine Quelle</span>'
            wert_html = formatierer(wert) if wert is not None else LEER
            zeilen.append(
                f"<tr><td>{e(beschriftung)}</td>"
                f'<td class="zahl">{wert_html}</td>'
                f"<td>{quelle_html}</td></tr>"
            )
        return f"""<h2>Objekt</h2><div class="tabellenrahmen"><table>
<thead><tr><th>Feld</th><th class="zahl">Wert</th><th>Quelle</th></tr></thead>
<tbody>{''.join(zeilen)}</tbody></table></div>"""

    def _rechnung(self, z: Any) -> str:
        b_gerechnet = (
            f' · gerechnet {prozent(z["b_gerechnet"])}' if z["b_gerechnet"] is not None else ""
        )
        return f"""<h2>Rechenkern</h2><div class="karte">
<div class="tabellenrahmen"><table><tbody>
<tr><td>Sanierungspuffer</td><td class="zahl">{euro(z["sanierungspuffer"])}</td>
    <td>{e(z["sanierungspuffer_quelle"] or "")}</td></tr>
<tr><td>Gesamtinvestition am gesetzlichen Boden (5/10)</td>
    <td class="zahl">{euro(z["gik"])}</td>
    <td>Kassengrenze {euro(self.k.kassengrenze)}</td></tr>
<tr><td>Jahreskaltmiete</td><td class="zahl">{euro(z["jahreskaltmiete"])}</td><td></td></tr>
<tr><td>Bewirtschaftungsquote b</td><td class="zahl">{prozent(z["b"])}</td>
    <td>{e(b_gerechnet.replace(" · ", ""))}</td></tr>
<tr><td>Rendite am gesetzlichen Boden (5/10)</td>
    <td class="zahl">{prozent(z["rendite"], 2)}</td>
    <td>Ziel {prozent(self.k("rendite.ziel"), 1)} &middot; der bestmögliche Fall,
        nicht die Rendite beim Höchstgebot</td></tr>
<tr><td>Bodenmiete (B.9a)</td><td class="zahl">{zahl(z["bodenmiete"], 2, "€/m²")}</td><td></td></tr>
<tr><td>Verkehrswert-Obergrenze (B.9b)</td><td class="zahl">{euro(z["vw_obergrenze"])}</td><td></td></tr>
</tbody></table></div></div>"""

    def _kaskade(self, kaskade: list[dict[str, Any]]) -> str:
        if not kaskade:
            return ""
        klassen = {"erfuellt": "erfuellt", "verletzt": "verletzt", "offen": "offen",
                   "warnung": "warnung", "n/a": "na"}
        # .get statt [] - die Kaskade ist ein schemafreier JSON-Block in der
        # Datenbank. Aendert eine spaetere Fassung ihren Aufbau, stirbt sonst
        # jede Seite ueber alten Zeilen (gemessen als HTTP 500).
        eintraege = "".join(
            f'<li class="{klassen.get(f.get("ergebnis", ""), "na")}">'
            f'<span class="zeichen">{e(f.get("zeichen") or "[?]")}</span>'
            f'<span class="regel">{e(f.get("regel") or "?")}</span>'
            f'<span><div>{e(f.get("begruendung") or "")}</div>'
            f'<div class="titel">{e(f.get("titel") or "")}'
            f'{" · als Warnflagge geführt" if f.get("modus") == "warnung" else ""}</div></span></li>'
            for f in kaskade if isinstance(f, dict)
        )
        return f'<h2>K.-o.-Prüfung, Regel für Regel</h2><div class="karte">' \
               f'<ul class="kaskade">{eintraege}</ul></div>'

    # -- Handpruefung --------------------------------------------------------

    def handpruefung(self, seite: Seite) -> bytes:
        zeilen = self._aktuelle("unvollstaendig")
        if not zeilen:
            inhalt = '<div class="karte"><p class="leer">Nichts in der Handprüfung.</p></div>'
        else:
            rumpf = "".join(self._handpruefung_zeile(seite, z) for z in zeilen)
            inhalt = f"""<div class="tabellenrahmen"><table>
<thead><tr><th>Aktenzeichen</th><th>Ort</th><th class="zahl">Verkehrswert</th>
<th>Was fehlt</th></tr></thead><tbody>{rumpf}</tbody></table></div>"""
        return seite.rahmen(
            "Handprüfung", inhalt,
            unterzeile="Objekte, bei denen eine Angabe fehlt. Eine Lücke ist kein Nein – "
                       "wer sie als Nein liest, filtert den Kanal statt den Markt.",
        )

    def _handpruefung_zeile(self, seite: Seite, z: Any) -> str:
        ziel = e(seite.url("objekt/" + str(z["id"])))
        fehlt = "; ".join(e(x) for x in json_feld(z["fehlend"], [])[:4])
        return (
            f'<tr><td><a href="{ziel}">{e(z["aktenzeichen"])}</a></td>'
            f'<td>{e(z["ort"] or "-")}</td><td class="zahl">{euro(z["verkehrswert"])}</td>'
            f"<td>{fehlt}</td></tr>"
        )

    # -- Aufgaben ------------------------------------------------------------

    def aufgaben(self, seite: Seite) -> bytes:
        offen = self.ablage.alle(
            "SELECT a.*, o.aktenzeichen, o.ort FROM aufgabe a"
            "  LEFT JOIN objekt o ON o.id = a.objekt_id"
            " WHERE a.status = 'offen' ORDER BY a.faellig IS NULL, a.faellig LIMIT 300"
        )
        erledigt = self.ablage.alle(
            "SELECT a.*, o.aktenzeichen, o.ort FROM aufgabe a"
            "  LEFT JOIN objekt o ON o.id = a.objekt_id"
            " WHERE a.status = 'erledigt' ORDER BY a.erledigt_am DESC LIMIT 60"
        )
        # Verfallen: der Termin ist vorbei oder aufgehoben. Getrennt gefuehrt,
        # damit die offene Liste nicht mit Fristen zuwaechst, die niemand mehr
        # einhalten kann - und trotzdem nachlesbar bleibt.
        verfallen = self.ablage.alle(
            "SELECT a.*, o.aktenzeichen, o.ort FROM aufgabe a"
            "  LEFT JOIN objekt o ON o.id = a.objekt_id"
            " WHERE a.status = 'verfallen' ORDER BY a.faellig DESC LIMIT 60"
        )
        heute = date.today().isoformat()

        knopf = (
            f'<form method="post" action="{e(seite.url("aufgaben/aktualisieren"))}">'
            '<button class="knopf" type="submit">Fristen aus den Terminen fortschreiben</button>'
            "</form>"
            '<p style="font-size:13px;color:var(--tinte-leise);margin:8px 0 0">'
            "Fristen wandern mit dem Kalender: eine Akteneinsicht entsteht, sobald der "
            "Termin näher als 30 Tage ist – auch ohne neuen Suchlauf. Das Abhaken der "
            "Akteneinsicht erzeugt die Aufgabe, die WEG-Protokolle anzufordern.</p>"
        )

        if not offen:
            liste = '<div class="karte"><p class="leer">Keine offenen Aufgaben.</p></div>'
        else:
            rumpf = "".join(self._aufgaben_zeile(seite, a, heute) for a in offen)
            liste = f"""<div class="tabellenrahmen"><table>
<thead><tr><th class="zahl">Fällig</th><th>Aufgabe</th><th>Auslöser</th><th></th></tr></thead>
<tbody>{rumpf}</tbody></table></div>"""

        alt = ""
        if erledigt:
            rumpf = "".join(self._aufgaben_zeile(seite, a, heute, offen=False) for a in erledigt)
            alt = f"""<details><summary>Erledigt ({len(erledigt)})</summary>
<div class="tabellenrahmen" style="margin-top:10px"><table>
<thead><tr><th class="zahl">Fällig</th><th>Aufgabe</th><th class="zahl">Erledigt</th><th></th></tr></thead>
<tbody>{rumpf}</tbody></table></div></details>"""

        vorbei = ""
        if verfallen:
            rumpf = "".join(self._aufgaben_zeile(seite, a, heute, offen=False)
                            for a in verfallen)
            gesamt = self.ablage.wert(
                "SELECT count(*) FROM aufgabe WHERE status = 'verfallen'") or 0
            vorbei = f"""<details><summary>Verfallen ({gesamt})</summary>
<p style="font-size:13px;color:var(--tinte-leise);margin:8px 0">Der Termin ist vorbei
oder wurde aufgehoben. Wird ein neuer Termin angesetzt, lebt die Aufgabe wieder auf.</p>
<div class="tabellenrahmen"><table>
<thead><tr><th class="zahl">Fällig</th><th>Aufgabe</th><th class="zahl">Verfallen</th><th></th></tr></thead>
<tbody>{rumpf}</tbody></table></div></details>"""

        return seite.rahmen(
            "Aufgaben", f'<div class="karte">{knopf}</div>' + liste + alt + vorbei,
            unterzeile="Nach Fälligkeit. Keine Erinnerungsketten, kein Countdown – "
                       "eine Aufgabe hat eine Frist und einen Status, sonst nichts.",
        )

    def _aufgaben_zeile(self, seite: Seite, a: Any, heute: str, offen: bool = True) -> str:
        ueberfaellig = ""
        if offen and a["faellig"] and a["faellig"] < heute:
            ueberfaellig = ' <span class="marker abgelehnt">überfällig</span>'

        ziel = seite.url(f"aufgabe/{a['id']}/{'erledigt' if offen else 'offen'}")
        beschriftung = "Erledigt" if offen else "Wieder öffnen"
        knopf = (f'<form method="post" action="{e(ziel)}">'
                 f'<button class="knopf klein" type="submit">{beschriftung}</button></form>')

        letzte = (f'<td>{e(a["quelle"])}</td>' if offen
                  else f'<td class="zahl">{e((a["erledigt_am"] or "")[:10])}</td>')
        klasse = "" if offen else ' class="erledigt"'
        return (
            f"<tr{klasse}>"
            f'<td class="zahl">{e(a["faellig"] or "–")}{ueberfaellig}</td>'
            f'<td><strong class="titel-text">{e(a["titel"])}</strong>'
            f'<div style="font-size:13px;color:var(--tinte-leise)">{e(a["beschreibung"])}</div></td>'
            f"{letzte}<td>{knopf}</td></tr>"
        )

    # -- Abdeckung -----------------------------------------------------------

    def abdeckung(self, seite: Seite) -> bytes:
        zeilen = self.ablage.alle(
            "SELECT land, count(*) AS anzahl, max(gesehen_am) AS zuletzt,"
            "       sum(CASE WHEN verkehrswert IS NULL THEN 1 ELSE 0 END) AS ohne_vw"
            "  FROM objekt GROUP BY land ORDER BY land"
        )
        gesamt = sum(z["anzahl"] for z in zeilen) or 1
        karten = "".join(
            f'<div class="karte"><h3 style="margin-top:0">{e(z["land"])}</h3>'
            f'<div class="balken"><i style="width:{z["anzahl"] / gesamt * 100:.1f}%"></i></div>'
            f'<p style="font-size:13px;color:var(--tinte-leise);margin:7px 0 0">'
            f'{z["anzahl"]} Objekte · {z["ohne_vw"]} ohne Verkehrswert · '
            f'zuletzt gesehen {e((z["zuletzt"] or "–")[:16])}</p></div>'
            for z in zeilen
        ) or '<div class="karte"><p class="leer">Noch keine Läufe.</p></div>'

        nicht_belegt = [
            land for land in ("brandenburg", "mecklenburg-vorpommern")
            if not self.k.nebenkostensatz(land, 25000)[1]
        ]
        hinweis = (
            f'<div class="warnung-kasten">Für {e(", ".join(nicht_belegt))} sind die '
            "Nebenkostensätze aus der Grunderwerbsteuer fortgeschrieben und "
            "<strong>nicht belegt</strong>. Vor einem Gebot beim Amtsgericht gegenprüfen "
            "und in <code>config.toml</code> berichtigen.</div>"
        ) if nicht_belegt else ""

        return seite.rahmen(
            "Abdeckung je Bundesland", hinweis + f'<div class="raster zwei">{karten}</div>',
            unterzeile="Wie viel gesichtet wurde und wie alt der Stand ist.",
        )

    # -- Referenzwerte -------------------------------------------------------

    def referenzwerte(self, seite: Seite) -> bytes:
        mieten = self.ablage.alle("SELECT * FROM referenz_miete ORDER BY ort")
        hausgeld = self.ablage.alle("SELECT * FROM referenz_hausgeld ORDER BY ort")

        def tabelle(zeilen: list[Any], spalten: list[tuple[str, str]], leer: str) -> str:
            if not zeilen:
                return f'<div class="karte"><p class="leer">{e(leer)}</p></div>'
            kopf = "".join(f"<th>{e(name)}</th>" for _, name in spalten)
            rumpf = "".join(
                "<tr>" + "".join(
                    f'<td>{e(z[feld]) if feld != "ist_belegt" else ("belegt" if z[feld] else "<b>nicht belegt</b>")}</td>'
                    for feld, _ in spalten
                ) + "</tr>"
                for z in zeilen
            )
            return f'<div class="tabellenrahmen"><table><thead><tr>{kopf}</tr></thead>' \
                   f"<tbody>{rumpf}</tbody></table></div>"

        formular_miete = f"""<details><summary>Mietreferenz erfassen</summary>
<form class="reihe" method="post" action="{e(seite.url("referenzwert/miete"))}"
      style="margin-top:12px">
  {feld_html("ort", "Ort", pflicht=True)}
  {feld_html("plz", "PLZ", breite="90px")}
  {feld_html("objektklasse", "Objektklasse", breite="150px")}
  {feld_html("unterer_rand", "unterer Rand €/m²", breite="120px")}
  {feld_html("median", "Median €/m²", breite="110px")}
  {feld_html("oberer_rand", "oberer Rand €/m²", breite="120px")}
  {feld_html("stand", "Stand (JJJJ-MM-TT)", breite="140px")}
  {feld_html("quelle", "Quelle", breite="220px")}
  {feld_html("ist_belegt", "Beleg", auswahl=("nein", "ja"))}
  <button class="knopf stark" type="submit">Speichern</button>
</form>
<p style="font-size:13px;color:var(--tinte-leise);margin:10px 0 0">
Der <strong>untere Rand</strong> ist der Wert, gegen den B.9a prüft. Setze
<em>Beleg</em> nur auf <em>ja</em>, wenn die Zahl aus einem Mietspiegel, einem
Gutachten oder einer Auskunft stammt – nicht bei einer Annahme. Ohne diese
Trennung wird aus einer Schätzung nach drei Wochen ein Fakt.</p></details>"""

        laender = [str(x) for x in self.k("sweep.laender")]
        formular_land = f"""<details><summary>Mietreferenz für ein ganzes Bundesland</summary>
<form class="reihe" method="post" action="{e(seite.url("referenzwert/miete"))}"
      style="margin-top:12px">
  {feld_html("land", "Bundesland", auswahl=tuple(laender))}
  {feld_html("unterer_rand", "unterer Rand €/m²", breite="120px")}
  {feld_html("stand", "Stand (JJJJ-MM-TT)", breite="140px")}
  {feld_html("quelle", "Quelle", breite="260px")}
  {feld_html("ist_belegt", "Beleg", auswahl=("nein", "ja"))}
  <button class="knopf stark" type="submit">Speichern</button>
</form>
<p style="font-size:13px;color:var(--tinte-leise);margin:10px 0 0">
Ein Landeswert gilt für <strong>jeden Ort des Landes, für den kein eigener
Wert eingetragen ist</strong>. Er ist keine Angabe über einen bestimmten Ort
und wird im Befund auch nicht als solche ausgegeben – dort steht dann
„Landeswert, NICHT ortsscharf". Fünf Zeilen genügen, damit B.9a überhaupt
rechnet; ein ortsscharfer Wert schlägt den Landeswert jederzeit.</p></details>"""

        formular_hausgeld = f"""<details><summary>Hausgeldreferenz erfassen</summary>
<form class="reihe" method="post" action="{e(seite.url("referenzwert/hausgeld"))}"
      style="margin-top:12px">
  {feld_html("ort", "Ort", pflicht=True)}
  {feld_html("baujahr_klasse", "Baujahrsklasse", breite="150px")}
  {feld_html("eur_je_qm", "€/m² und Monat", breite="130px")}
  {feld_html("flaeche", "Bezugsfläche m²", breite="130px")}
  {feld_html("stand", "Stand (JJJJ-MM-TT)", breite="140px")}
  {feld_html("quelle", "Quelle", breite="220px")}
  {feld_html("ist_belegt", "Beleg", auswahl=("nein", "ja"))}
  <button class="knopf stark" type="submit">Speichern</button>
</form></details>"""

        return seite.rahmen(
            "Referenzwerte",
            "<h2>Mieten</h2>" + formular_miete + formular_land
            + tabelle(mieten, [("ort", "Ort"), ("ebene", "Ebene"),
                               ("objektklasse", "Klasse"),
                               ("unterer_rand", "unterer Rand"), ("median", "Median"),
                               ("oberer_rand", "oberer Rand"), ("stand", "Stand"),
                               ("quelle", "Quelle"), ("ist_belegt", "Beleg")],
                       "Keine Mietreferenzen hinterlegt. B.9a bleibt damit überall offen – "
                       "es wird nichts geschätzt.")
            + "<h2>Hausgeld</h2>" + formular_hausgeld
            + tabelle(hausgeld, [("ort", "Ort"), ("baujahr_klasse", "Baujahrsklasse"),
                                 ("eur_je_qm", "€/m²"), ("stand", "Stand"),
                                 ("quelle", "Quelle"), ("ist_belegt", "Beleg")],
                      "Keine Hausgeldreferenzen hinterlegt."),
            unterzeile="ist_belegt trennt gemessene von angenommenen Werten. Ohne diese "
                       "Trennung wird aus einer Schätzung nach drei Wochen ein Fakt.",
        )

    # -- Regeln und Entscheidungen -------------------------------------------

    def regeln(self, seite: Seite) -> bytes:
        staende = self.ablage.alle("SELECT * FROM regelstand ORDER BY id DESC LIMIT 30")
        entscheidungen = self.ablage.alle("SELECT * FROM entscheidung ORDER BY datum DESC LIMIT 50")
        aktueller = self.ablage.eine("SELECT * FROM regelstand ORDER BY id DESC LIMIT 1")

        kippend = self.ablage.kippende_ablehnungen(aktueller["id"]) if aktueller else []
        kipp_html = ""
        if kippend:
            rumpf = "".join(self._kipp_zeile(seite, z) for z in kippend[:100])
            kipp_html = f"""<h2>Ablehnungen aus früheren Regelständen</h2>
<div class="warnung-kasten">Diese {len(kippend)} Ablehnungen sind unter einem anderen
Regelstand entstanden. Nach einer Änderung an <code>config.toml</code> sind sie neu
zu prüfen – sie können kippen.</div>
<div class="tabellenrahmen"><table><thead><tr><th>Aktenzeichen</th><th>Ort</th>
<th>Regel</th><th>Abgelehnt am</th><th>Regelstand</th></tr></thead>
<tbody>{rumpf}</tbody></table></div>"""

        stand_rumpf = "".join(
            f'<tr><td class="zahl">{z["id"]}</td><td>{e(z["datum"])}</td>'
            f'<td class="quelle">{e(z["datei_hash"][:16])}</td>'
            f'<td>{e(z["begruendung"] or z["aenderung"] or "–")}</td></tr>'
            for z in staende
        ) or '<tr><td colspan="4" class="leer">Noch kein Regelstand erfasst.</td></tr>'

        ents_rumpf = "".join(
            f'<tr><td>{e(z["datum"])}</td><td><strong>{e(z["thema"])}</strong></td>'
            f'<td>{e(z["entscheidung"])}</td><td>{e(z["begruendung"])}</td>'
            f'<td class="quelle">{e(z["betroffene_regeln"])}</td></tr>'
            for z in entscheidungen
        ) or ('<tr><td colspan="5" class="leer">Keine Entscheidungen erfasst. '
              "B.1 ist die erste, die ansteht.</td></tr>")

        b1 = self.k.regel("b1")
        b1_kasten = (
            '<div class="merksatz"><strong>B.1 ist eine offene Entscheidung.</strong>'
            "An vier belegten Datenpunkten (Hausgeld 4,27–6,28 €/m²) lehnt die Regel das "
            "gesamte Suchsegment ab, weil sie das Hausgeld einschließlich umlagefähiger "
            "Heizkosten gegen die Kaltmiete stellt. Sie läuft deshalb als "
            f"<strong>{e(b1.get('modus'))}</strong> – bis der Nutzer entschieden hat. "
            "Umstellen in <code>config.toml</code> unter <code>[regeln.b1] modus</code>.</div>"
            if b1.get("modus") == "warnung" else ""
        )

        verlauf = self.git.verlauf(25)
        verlauf_html = (
            '<h2>Git-Verlauf von /config/zvg</h2><div class="tabellenrahmen"><table>'
            "<thead><tr><th>Kennung</th><th>Datum</th><th>Meldung</th></tr></thead><tbody>"
            + "".join(
                f'<tr><td class="quelle">{e(c["kennung"])}</td><td>{e(c["datum"][:19])}</td>'
                f'<td>{e(c["meldung"])}</td></tr>' for c in verlauf
            ) + "</tbody></table></div>"
        ) if verlauf else (
            '<div class="karte"><p class="leer">/config/zvg ist (noch) kein Git-Repository. '
            "Es wird beim ersten Lauf angelegt.</p></div>"
        )

        formular = f"""<details><summary>Entscheidung festhalten</summary>
<form class="reihe" method="post" action="{e(seite.url("entscheidung"))}"
      style="margin-top:12px">
  {feld_html("thema", "Thema", breite="200px", pflicht=True)}
  {feld_html("entscheidung", "Entscheidung", breite="260px", pflicht=True)}
  {feld_html("betroffene_regeln", "Betroffene Regeln", breite="150px")}
  {feld_html("begruendung", "Begründung", art="mehrzeilig")}
  <button class="knopf stark" type="submit">Festhalten</button>
</form>
<p style="font-size:13px;color:var(--tinte-leise);margin:10px 0 0">
Eine Entscheidung ist eine Notiz, keine Regeländerung. Ändert sie das
Regelwerk, ist sie danach in <code>config.toml</code> nachzuziehen – erst
das erzeugt einen neuen Regelstand und zeigt, welche Ablehnungen kippen.</p>
</details>"""

        return seite.rahmen(
            "Regeln und Entscheidungen",
            b1_kasten + kipp_html + formular
            + '<h2>Regelstände</h2><div class="tabellenrahmen"><table><thead><tr>'
              '<th class="zahl">Nr.</th><th>Datum</th><th>Prüfsumme</th><th>Begründung</th>'
              f"</tr></thead><tbody>{stand_rumpf}</tbody></table></div>"
            + '<h2>Entscheidungen</h2><div class="tabellenrahmen"><table><thead><tr>'
              "<th>Datum</th><th>Thema</th><th>Entscheidung</th><th>Begründung</th>"
              f"<th>Regeln</th></tr></thead><tbody>{ents_rumpf}</tbody></table></div>"
            + verlauf_html,
            unterzeile="Jede Bewertung merkt sich, unter welchem Regelstand sie entstand.",
        )

    def _kipp_zeile(self, seite: Seite, z: Any) -> str:
        ziel = e(seite.url("objekt/" + str(z["objekt_id"])))
        kennung = e((z["datei_hash"] or "")[:12])
        return (
            f'<tr><td><a href="{ziel}">{e(z["aktenzeichen"])}</a></td>'
            f'<td>{e(z["ort"] or "-")}</td><td>{e(z["regel"])}</td>'
            f'<td>{e(z["datum"])}</td><td class="quelle">{kennung}</td></tr>'
        )

    # -- Laeufe --------------------------------------------------------------

    def laeufe(self, seite: Seite) -> bytes:
        zeilen = self.ablage.alle("SELECT * FROM lauf ORDER BY id DESC LIMIT 100")
        if not zeilen:
            inhalt = '<div class="karte"><p class="leer">Noch keine Läufe.</p></div>'
        else:
            rumpf = "".join(
                f'<tr><td>{e(z["beginn"][:19])}</td>'
                f'<td><span class="marker {"abgelehnt" if z["status"] == "fehler" else "treffer"}">'
                f'{e(z["status"])}</span></td>'
                f'<td class="zahl">{z["gesichtet"]}</td><td class="zahl">{z["neu"]}</td>'
                f'<td class="zahl">{z["treffer"]}</td><td class="zahl">{z["handpruefung"]}</td>'
                f'<td class="zahl">{z["abgelehnt"]}</td>'
                f'<td class="zahl">{zahl(z["dauer"], 1, "s")}</td>'
                f'<td>{e(z["meldung"][:200])}</td></tr>'
                for z in zeilen
            )
            inhalt = f"""<div class="tabellenrahmen"><table><thead><tr>
<th>Beginn</th><th>Status</th><th class="zahl">Gesichtet</th><th class="zahl">Neu</th>
<th class="zahl">Treffer</th><th class="zahl">Handprüfung</th><th class="zahl">Abgelehnt</th>
<th class="zahl">Dauer</th><th>Meldung</th></tr></thead><tbody>{rumpf}</tbody></table></div>"""
        diagnosekarte = f"""<div class="karte">
  <h3 style="margin-top:0">Diagnosebericht</h3>
  <p style="margin:0 0 10px">Prüft, was läuft und was fehlt, und sammelt die
  Warnungen und Fehler seit dem Start. Zum Weitergeben gedacht – an den
  Entwickler oder in ein Gespräch mit einem Sprachmodell.</p>
  <a class="knopf stark" href="{e(seite.url("diagnose"))}" download="zvg-diagnose.md">Bericht ansehen</a>
  <a class="knopf" href="{e(seite.url("diagnose/voll"))}" download="zvg-diagnose-voll.md">Mit Objektstichprobe</a>
  <p style="font-size:13px;color:var(--tinte-leise);margin:10px 0 0">
  Der Bericht enthält <strong>keine</strong> Zugangsschlüssel und keine Tokens –
  nur den Vermerk, ob sie gesetzt sind. Aktenzeichen und Orte sind öffentliche
  Gerichtsdaten; die Stichprobe zeigt sie trotzdem nur auf ausdrücklichen Wunsch.
  Auf der Kommandozeile: <code>python3 diagnose.py --voll</code></p>
</div>
<details><summary>Mitgelieferte Vorlagen einspielen</summary>
<p style="font-size:13.5px;margin:10px 0">Dateien unter <code>{e(str(self.k("ablage.konfig_dir")))}</code>
werden von einem Update <strong>absichtlich nie</strong> überschrieben – sonst
gingen eigene Änderungen verloren. Der Preis: wer früh installiert hat, behält
eine veraltete Fassung, ohne es zu merken. Hier lässt sie sich einspielen; die
bisherige wird daneben gesichert, nicht weggeworfen. Der Diagnosebericht sagt,
ob es sich lohnt.</p>
<form method="post" action="{e(seite.url("vorlage/erneuern/gemeinden.csv"))}"
      style="display:inline">
  <button class="knopf" type="submit">gemeinden.csv einspielen</button></form>
<form method="post" action="{e(seite.url("vorlage/erneuern/config.toml"))}"
      style="display:inline;margin-left:6px">
  <button class="knopf" type="submit">config.toml einspielen</button></form>
<p style="font-size:13px;color:var(--offen);margin:10px 0 0">
<strong>Achtung bei config.toml:</strong> das setzt dein Regelwerk auf die
Auslieferungsfassung zurück und erzeugt beim nächsten Start einen neuen
Regelstand.</p>
</details>"""

        return seite.rahmen(
            "Läufe", diagnosekarte + inhalt,
            unterzeile="Ein Suchlauf, der still scheitert, ist schlimmer als keiner – "
                       "er erzeugt den Eindruck, es gäbe nichts.",
        )


def _ja_nein(wert: Any) -> str:
    if wert is None:
        return LEER
    if isinstance(wert, (int, float)) and not isinstance(wert, bool):
        return "ja" if wert else "nein"
    return "ja" if wert else "nein"


# ---------------------------------------------------------------------------
#  Der Server
# ---------------------------------------------------------------------------


class Dienst:
    """Haelt Konfiguration, Ablage und den Laufausloeser zusammen."""

    def __init__(self, k: Konfig, ablage: Ablage) -> None:
        self.k = k
        self.ablage = ablage
        self.ansichten = Ansichten(k, ablage)
        self.letzter_fehler: str | None = None
        self.meldung: str | None = None

    @property
    def modell(self) -> Any:
        """Das Sprachmodell fuer die Dossier-Fliesstexte, falls eingeschaltet."""
        from llm import Modell
        return Modell(self.k)

    def konfiguration_neu_lesen(self) -> bool:
        """Liest config.toml neu, falls sie sich geaendert hat.

        Gibt True zurueck, wenn sich die Pruefsumme geaendert hat. Eine
        geaenderte Pruefsumme ist ein neuer Regelstand (Paragraph 12) - er wird
        gleich mit vermerkt, damit spaeter beantwortbar bleibt, welche
        Fassung galt.
        """
        import konfig as konfig_modul

        alt = self.k.datei_hash
        try:
            neu = konfig_modul.lade(self.k.pfad)
        except konfig_modul.KonfigFehler as fehler:
            log.error("Konfiguration liess sich nicht neu einlesen: %s", fehler)
            return False

        self.k = neu
        self.ansichten.k = neu
        if neu.datei_hash == alt:
            return False

        regelstand_id, ist_neu = self.ablage.regelstand_sichern(neu.regelstand())
        if ist_neu:
            kippend = self.ablage.kippende_ablehnungen(regelstand_id)
            log.warning(
                "Neuer Regelstand Nr. %d (%s). %d frühere Ablehnung(en) stammen aus "
                "einem anderen Regelstand und sind neu zu prüfen.",
                regelstand_id, neu.datei_hash[:16], len(kippend),
            )
        return True

    def lauf_starten(self) -> str:
        """Startet einen Suchlauf im Hintergrund.

        Der Lauf muss von Hand ausloesbar sein - Knopf in der Oberflaeche
        und Webhook fuer HA-Automationen.
        """
        # Die Sperre sitzt in zvgsweep und gilt fuer JEDEN Ausloeser -
        # Zeitplan, Knopf, Webhook und --sofort. Sie hier zu halten hiesse,
        # dass der Zeitplan sie nicht kennt.
        from zvgsweep import laeuft_gerade
        if laeuft_gerade():
            return "Es laeuft bereits ein Suchlauf."

        def arbeit() -> None:
            try:
                from zvgsweep import LaeuftBereits, Sweep
                try:
                    Sweep(self.k, self.ablage).lauf()
                except LaeuftBereits:
                    return
                self.letzter_fehler = None
            except Exception as fehler:      # noqa: BLE001
                self.letzter_fehler = f"{type(fehler).__name__}: {fehler}"
                log.exception("Suchlauf aus der Oberflaeche fehlgeschlagen")

        threading.Thread(target=arbeit, name="zvg-lauf", daemon=True).start()
        return "Suchlauf gestartet."


def feld_html(name: str, beschriftung: str, art: str = "text",
              wert: str = "", breite: str = "", pflicht: bool = False,
              auswahl: tuple[str, ...] = ()) -> str:
    """Ein beschriftetes Eingabefeld. Kein JavaScript, nur HTML."""
    kennung = f"f_{name}"
    if auswahl:
        moeglichkeiten = "".join(
            f'<option value="{e(m)}"{" selected" if m == wert else ""}>{e(m)}</option>'
            for m in auswahl
        )
        eingabe = f'<select id="{kennung}" name="{e(name)}">{moeglichkeiten}</select>'
    elif art == "mehrzeilig":
        eingabe = (f'<textarea id="{kennung}" name="{e(name)}"'
                   f'{" required" if pflicht else ""}>{e(wert)}</textarea>')
    else:
        stil_breite = f' style="min-width:{breite}"' if breite else ""
        eingabe = (f'<input id="{kennung}" name="{e(name)}" type="{e(art)}" '
                   f'value="{e(wert)}"{stil_breite}{" required" if pflicht else ""}>')
    return f'<label for="{kennung}">{e(beschriftung)}{eingabe}</label>'


def _kommazahl(roh: str | None) -> float | None:
    """Deutsche oder englische Schreibweise. Unlesbar -> None, nie 0."""
    if roh is None:
        return None
    text = str(roh).strip().replace(" ", "").replace("€", "")
    if not text:
        return None
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def neu_bewerten(k: Konfig, ablage: Ablage, objekt_id: int) -> None:
    """Rechnet ein Objekt nach einer Handeingabe neu durch.

    Die Bewertung merkt sich dabei den heute geltenden Regelstand.
    """
    import regeln
    from regeln import Herkunft, Objekt

    z = ablage.eine("SELECT * FROM objekt WHERE id = ?", objekt_id)
    if z is None:
        return
    quellen_roh = json_feld(z["quelle_je_feld"], {})
    quellen = {}
    for feld, name in quellen_roh.items():
        try:
            quellen[feld] = Herkunft(name)
        except ValueError:
            continue

    objekt = Objekt(
        aktenzeichen=z["aktenzeichen"], land=z["land"], ort=z["ort"], plz=z["plz"],
        strasse=z["strasse"], objektart=z["objektart"], gericht=z["gericht"], url=z["url"],
        verkehrswert=z["verkehrswert"], flaeche=z["flaeche"],
        wohnungseigentum=_wahrheit(z["wohnungseigentum"]), mea=z["mea"],
        baujahr=z["baujahr"], sanierungsjahr=z["sanierungsjahr"],
        denkmal=_wahrheit(z["denkmal"]), innenbesichtigung=_wahrheit(z["innenbesichtigung"]),
        vermietet=_wahrheit(z["vermietet"]), leerstand=_wahrheit(z["leerstand"]),
        abgeschlossen=_wahrheit(z["abgeschlossen"]), energieklasse=z["energieklasse"],
        ist_miete_jahr=z["ist_miete"], hausgeld_monat=z["hausgeld"],
        bog_instandsetzung=z["bog_instandsetzung"], vervielfaeltiger=z["vervielfaeltiger"],
        instandhaltungsstau=_wahrheit(z["instandhaltungsstau"]),
        weg_protokolle_eingesehen=_wahrheit(z["weg_protokolle_eingesehen"]),
        ruecklage_eingesehen=_wahrheit(z["ruecklage_eingesehen"]),
        abt_ii=z["abt_ii"], aufgehoben=_wahrheit(z["aufgehoben"]),
        zustandstext=z["zustandstext"], gutachtenzitat=z["gutachtenzitat"],
        einwohner=z["einwohner"], quellen=quellen,
    )
    untergrenze, belegt, ebene = ablage.marktuntergrenze(z["ort"], land=z["land"])
    bewertung = regeln.bewerte(objekt, k, marktuntergrenze=untergrenze,
                               marktuntergrenze_belegt=belegt,
                               marktuntergrenze_ebene=ebene)
    regelstand_id, _ = ablage.regelstand_sichern(k.regelstand())
    ablage.bewertung_sichern(objekt_id, bewertung, regelstand_id)


def _wahrheit(wert: Any) -> bool | None:
    """SQLite kennt kein bool. 1/0 zu True/False, NULL bleibt None."""
    return None if wert is None else bool(wert)


def _objektnummer(pfad: str) -> int | None:
    """Die Objektnummer aus einem Pfad, oder None.

    Vorher stand dort ein blankes int(). Acht Adressen antworteten deshalb
    mit HTTP 500 und einem Traceback samt Quellcode und Dateipfaden -
    /objekt/abc, /dossier/abc, /kontext/abc, /objekt/1.5, /objekt/1%2F2 und
    die POST-Adressen per GET aufgerufen.
    """
    teile = pfad.split("/")
    if len(teile) < 2 or len(teile) > 2:
        # /objekt/1/merkmal ist eine POST-Adresse - per GET gibt es sie nicht.
        return None
    try:
        nummer = int(teile[1])
    except (TypeError, ValueError):
        return None
    return nummer if 0 < nummer < 2**31 else None


def markdown_karte(k: Konfig, ablage: Ablage) -> str:
    """Die Karte fuers normale HA-Dashboard - ohne HACS.

    Die fuenf obersten Objekte, Anzahl offener, Zeit seit letztem Lauf,
    und die Zeile 'Kein Gebot ohne Akteneinsicht'.
    """
    treffer = ablage.alle(
        "SELECT o.aktenzeichen, o.ort, o.verkehrswert, b.hoechstgebot, b.traegt_nicht"
        "  FROM bewertung b JOIN objekt o ON o.id = b.objekt_id"
        " WHERE b.status = 'treffer'"
        "   AND b.id = (SELECT max(id) FROM bewertung WHERE objekt_id = o.id)"
        " ORDER BY b.hoechstgebot DESC LIMIT 5"
    )
    offen = ablage.wert(
        "SELECT count(*) FROM bewertung b WHERE b.status = 'unvollstaendig'"
        "   AND b.id = (SELECT max(id) FROM bewertung WHERE objekt_id = b.objekt_id)"
    ) or 0
    lauf = ablage.letzter_lauf()

    zeilen = ["## ZVG-Assistent", ""]
    if treffer:
        zeilen.append("| Aktenzeichen | Ort | Verkehrswert | Höchstgebot |")
        zeilen.append("|---|---|---:|---:|")
        for t in treffer:
            hg = f"{t['hoechstgebot']:,.0f} €".replace(",", ".") if t["hoechstgebot"] else "–"
            if t["traegt_nicht"]:
                hg += " *"
            vw = f"{t['verkehrswert']:,.0f} €".replace(",", ".") if t["verkehrswert"] else "–"
            zeilen.append(f"| {t['aktenzeichen']} | {t['ort'] or '–'} | {vw} | {hg} |")
        zeilen.append("")
        zeilen.append("\\* Höchstgebot trägt noch nicht – Hausgeld und Ist-Miete nicht belegt.")
    else:
        zeilen.append("_Keine Treffer._")
    zeilen.append("")
    zeilen.append(f"**{offen}** Objekte in der Handprüfung.")
    if lauf:
        zeilen.append(f"Letzter Lauf: {lauf['beginn'][:16]} ({lauf['status']}).")
    else:
        zeilen.append("Noch kein Lauf.")
    zeilen.append("")
    zeilen.append(f"> **{MERKSATZ}**")
    return "\n".join(zeilen)


class Griff(BaseHTTPRequestHandler):
    """HTTP-Griff. Wird von starte() mit dem Dienst versorgt."""

    dienst: Dienst
    server_version = "zvgsweep"
    sys_version = ""

    # -- Ingress -------------------------------------------------------------

    def _praefix(self) -> str:
        """Der Ingress-Praefix aus dem Header X-Ingress-Path.

        Ohne ihn (Aufruf ausserhalb von Home Assistant) ist er leer und die
        Links zeigen auf die Wurzel.
        """
        kopf = str(self.dienst.k("web.ingress_header", "X-Ingress-Path"))
        return (self.headers.get(kopf) or "").rstrip("/")

    def _pfad(self) -> tuple[str, dict[str, list[str]]]:
        zerlegt = urlparse(self.path)
        pfad = zerlegt.path
        praefix = self._praefix()
        if praefix and pfad.startswith(praefix):
            pfad = pfad[len(praefix):]
        return pfad.strip("/"), parse_qs(zerlegt.query)

    # -- Antworten -----------------------------------------------------------

    def _sende(self, inhalt: bytes, typ: str = "text/html; charset=utf-8", code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", typ)
        self.send_header("Content-Length", str(len(inhalt)))
        self.send_header("X-Content-Type-Options", "nosniff")
        # Die Oberflaeche geht nicht nach aussen und laedt nichts nach.
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'self'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(inhalt)

    def _weiter(self, ziel: str) -> None:
        self.send_response(303)
        self.send_header("Location", ziel or "./")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # -- Wege ----------------------------------------------------------------

    def do_GET(self) -> None:       # noqa: N802 - von BaseHTTPRequestHandler vorgegeben
        try:
            self._wege()
        except KonfigFehler as fehler:
            # Ein fehlender Schwellenwert ist kein Programmfehler, sondern eine
            # unvollstaendige Konfiguration - und die hat einen Knopf.
            log.warning("Fehlende Einstellung beim Aufbau von %s: %s", self.path, fehler)
            self._sende(self._seite_fehlende_einstellung(fehler), code=500)
        except Exception:            # noqa: BLE001 - der Server darf nicht sterben
            log.exception("Fehler beim Ausliefern von %s", self.path)
            # Der Traceback gehoert ins Protokoll, nicht in die Antwort. Er
            # enthaelt Quellcode und Dateipfade; hinter dem Ingress ist das
            # ein geringes Risiko, bei einem blossen docker run nicht. Der
            # Diagnosebericht fuehrt den Protokollring und damit den Fehler.
            traceback.format_exc()          # ins Protokoll ueber log.exception
            seite = Seite(self._praefix())
            self._sende(
                seite.rahmen("Fehler", '<div class="warnung-kasten">'
                             "<strong>Beim Aufbau der Seite ist ein Fehler "
                             "aufgetreten.</strong>"
                             "<p style=\"margin:8px 0 0\">Was genau, steht im "
                             "Protokoll und im Diagnosebericht unter "
                             "<em>Warnungen und Fehler seit dem Start</em>.</p></div>"),
                code=500,
            )

    def _nicht_gefunden(self, pfad: str) -> None:
        """Eine unbekannte oder unbrauchbare Adresse. Kein Programmfehler."""
        seite = Seite(self._praefix())
        self._sende(
            seite.rahmen("Nicht gefunden",
                         '<div class="karte"><p class="leer">Diese Adresse gibt es '
                         "nicht.</p></div>"),
            code=404,
        )

    def _seite_fehlende_einstellung(self, fehler: Exception) -> bytes:
        """Sagt, welche Einstellung fehlt - und bietet den Nachtrag an.

        Der Anlass ist belegt: config.toml unter /config/zvg wird bei einem
        Update absichtlich nie ueberschrieben. Spaeter dazugekommene
        Abschnitte fehlen dort, und der erste Aufruf, der sie braucht, lief
        bisher in einen Traceback.
        """
        import konfig as konfig_modul

        seite = Seite(self._praefix())
        try:
            fehlend = konfig_modul.fehlende_schluessel(self.dienst.k.pfad)
        except Exception:                       # noqa: BLE001
            fehlend = []

        stuecke = [
            '<div class="warnung-kasten">',
            "<strong>Deiner Konfiguration fehlt eine Einstellung.</strong>",
            f'<p style="margin:8px 0 0"><code>{e(str(fehler))}</code></p>',
            "</div>",
            '<div class="karte">',
            f"<p><code>{e(str(self.dienst.k.pfad))}</code> wird bei einem Update "
            "<strong>absichtlich nie \u00fcberschrieben</strong> \u2013 sonst gingen "
            "deine eigenen \u00c4nderungen verloren. Der Preis: Einstellungen, die in "
            "einer neueren Fassung dazugekommen sind, fehlen dort, und die "
            "zugeh\u00f6rigen Teile brechen ab.</p>",
        ]
        if fehlend:
            stuecke.append(f"<p>Es fehlen <strong>{len(fehlend)}</strong> Einstellungen:</p>")
            # Vollstaendig, nicht die ersten zwanzig. Eine Liste, die still
            # abschneidet, verschweigt genau die Einstellung, wegen der die
            # Seite gerade da ist.
            stuecke.append("<ul>" + "".join(
                f"<li><code>{e(name)}</code></li>" for name, _ in fehlend) + "</ul>")
        stuecke.append(
            "<p>Der Nachtrag setzt nur die <em>fehlenden</em> Schl\u00fcssel; vorhandene "
            "Werte und alle Kommentare bleiben unangetastet, und die bisherige Fassung "
            "wird daneben gesichert.</p>")
        if fehlend:
            stuecke.append(
                f'<form method="post" action="{e(seite.url("konfig/ergaenzen"))}">'
                '<button class="knopf stark" type="submit">'
                "Fehlende Einstellungen jetzt nachtragen</button></form>")
        else:
            stuecke.append(
                "<p>Es fehlt allerdings nichts, was die mitgelieferte Fassung kennt \u2013 "
                "der Schl\u00fcssel oben wurde von Hand entfernt oder umbenannt.</p>")
        stuecke.append("</div>")

        return seite.rahmen(
            "Eine Einstellung fehlt", "\n".join(stuecke),
            unterzeile="Kein Programmfehler \u2013 eine unvollst\u00e4ndige Konfiguration.",
        )

    do_HEAD = do_GET

    def _formular(self) -> dict[str, str]:
        """Liest ein abgeschicktes Formular."""
        laenge = int(self.headers.get("Content-Length") or 0)
        if not laenge or laenge > 1_000_000:
            return {}
        rohdaten = self.rfile.read(laenge).decode("utf-8", "replace")
        return {name: werte[0] for name, werte in parse_qs(rohdaten, keep_blank_values=True).items()}

    def do_POST(self) -> None:      # noqa: N802
        try:
            self._post_wege()
        except Exception:            # noqa: BLE001 - der Server darf nicht sterben
            log.exception("Fehler beim Verarbeiten von %s", self.path)
            self.dienst.meldung = f"Fehlgeschlagen: {traceback.format_exc().splitlines()[-1]}"
            self._weiter(self._zurueck())

    def _zurueck(self, pfad: str = "") -> str:
        praefix = self._praefix()
        ziel = f"{praefix}/{pfad.lstrip('/')}" if praefix else f"/{pfad.lstrip('/')}"
        return ziel

    def _post_wege(self) -> None:
        pfad, _ = self._pfad()
        ablage = self.dienst.ablage
        k = self.dienst.k

        if pfad in ("lauf", "webhook/lauf"):
            meldung = self.dienst.lauf_starten()
            if pfad.startswith("webhook"):
                self._sende(json.dumps({"meldung": meldung}).encode("utf-8"),
                            "application/json; charset=utf-8")
            else:
                self.dienst.meldung = meldung
                self._weiter(self._zurueck())
            return

        formular = self._formular()

        # -- Aufgaben --------------------------------------------------------
        if pfad.startswith("aufgabe/"):
            teile = pfad.split("/")
            aufgabe_id = int(teile[1])
            was = teile[2] if len(teile) > 2 else "erledigt"
            if was == "offen":
                aufgaben.oeffne(ablage, aufgabe_id)
                self.dienst.meldung = "Aufgabe wieder geöffnet."
            else:
                aufgaben.erledige(ablage, aufgabe_id, k)
                self.dienst.meldung = "Aufgabe erledigt. Folgeaufgaben wurden fortgeschrieben."
            self._weiter(self._zurueck("aufgaben"))
            return

        if pfad == "aufgaben/aktualisieren":
            anzahl = aufgaben.aktualisiere(k, ablage)
            self.dienst.meldung = (
                f"{anzahl} neue Aufgabe(n) aus den Terminen abgeleitet."
                if anzahl else "Keine neuen Aufgaben – alle Fristen sind bereits erfasst."
            )
            self._weiter(self._zurueck("aufgaben"))
            return

        # -- Entscheidungen (Paragraph 12) -----------------------------------
        if pfad == "entscheidung":
            thema = formular.get("thema", "").strip()
            entscheidung = formular.get("entscheidung", "").strip()
            if not thema or not entscheidung:
                self.dienst.meldung = "Thema und Entscheidung dürfen nicht leer sein."
            else:
                ablage.entscheidung_sichern(
                    thema=thema, entscheidung=entscheidung,
                    begruendung=formular.get("begruendung", ""),
                    betroffene_regeln=formular.get("betroffene_regeln", ""),
                )
                self.dienst.meldung = (
                    "Entscheidung festgehalten. Ändert sie eine Regel, ist sie jetzt "
                    "noch in config.toml nachzuziehen – erst das erzeugt einen neuen "
                    "Regelstand."
                )
            self._weiter(self._zurueck("regeln"))
            return

        # -- Referenzwerte ---------------------------------------------------
        if pfad == "referenzwert/miete":
            # Ein Landeswert wird unter dem Schluessel "land:<name>" gefuehrt.
            # Er gilt fuer jeden Ort des Landes, fuer den kein eigener Wert
            # eingetragen ist - und wird im Befund als Landeswert
            # gekennzeichnet, nie als ortsscharfe Angabe.
            land = formular.get("land", "").strip()
            ebene = "land" if land else "ort"
            ort = f"land:{land}" if land else formular.get("ort", "").strip()
            if not ort:
                self.dienst.meldung = "Ohne Ort oder Land kein Referenzwert."
            else:
                ablage.referenz_miete_sichern(
                    ort=ort, ebene=ebene,
                    plz=formular.get("plz", ""),
                    objektklasse=formular.get("objektklasse", ""),
                    unterer_rand=_kommazahl(formular.get("unterer_rand")),
                    median=_kommazahl(formular.get("median")),
                    oberer_rand=_kommazahl(formular.get("oberer_rand")),
                    quelle=formular.get("quelle", ""),
                    stand=formular.get("stand", ""),
                    ist_belegt=formular.get("ist_belegt") == "ja",
                )
                self.dienst.meldung = (
                    f"Mietreferenz für das Land {land} gespeichert – sie gilt "
                    "für jeden Ort ohne eigenen Wert." if land
                    else f"Mietreferenz für {ort} gespeichert.")
            self._weiter(self._zurueck("referenzwerte"))
            return

        if pfad == "referenzwert/hausgeld":
            ort = formular.get("ort", "").strip()
            if not ort:
                self.dienst.meldung = "Ohne Ort kein Referenzwert."
            else:
                ablage.referenz_hausgeld_sichern(
                    ort=ort,
                    baujahr_klasse=formular.get("baujahr_klasse", ""),
                    eur_je_qm=_kommazahl(formular.get("eur_je_qm")),
                    flaeche=_kommazahl(formular.get("flaeche")),
                    quelle=formular.get("quelle", ""),
                    stand=formular.get("stand", ""),
                    ist_belegt=formular.get("ist_belegt") == "ja",
                )
                self.dienst.meldung = f"Hausgeldreferenz für {ort} gespeichert."
            self._weiter(self._zurueck("referenzwerte"))
            return

        # -- Merkmale aus der Akteneinsicht ----------------------------------
        if pfad.startswith("objekt/") and pfad.endswith("/merkmal"):
            objekt_id = int(pfad.split("/")[1])
            self._merkmal_setzen(objekt_id, formular)
            self._weiter(self._zurueck(f"objekt/{objekt_id}"))
            return

        # -- Fehlende Einstellungen nachtragen -------------------------------
        if pfad == "konfig/ergaenzen":
            import konfig as konfig_modul
            try:
                nachgetragen, sicherung = konfig_modul.ergaenze_fehlende(k.pfad)
            except konfig_modul.KonfigFehler as fehler:
                self.dienst.meldung = f"Nachtragen gescheitert: {fehler}"
                self._weiter(self._zurueck("laeufe"))
                return
            # IMMER neu einlesen, nicht nur wenn wir selbst etwas geaendert
            # haben. Die Datei kann auch von aussen berichtigt worden sein -
            # mit dem File-Editor oder beim Start eines anderen Vorgangs -,
            # und dann gaelte im laufenden Dienst weiter die alte Fassung.
            neu_geladen = self.dienst.konfiguration_neu_lesen()

            if nachgetragen:
                self.dienst.meldung = (
                    f"{len(nachgetragen)} Einstellung(en) nachgetragen: "
                    f"{', '.join(nachgetragen)}. Die bisherige Fassung liegt als "
                    f"{sicherung.name} daneben."
                )
            elif neu_geladen:
                self.dienst.meldung = (
                    "Es fehlte nichts, aber die Datei hatte sich geändert – "
                    "sie ist jetzt neu eingelesen."
                )
            else:
                self.dienst.meldung = "Es fehlte nichts."
            self._weiter(self._zurueck("laeufe"))
            return

        # -- Mitgelieferte Vorlage einspielen --------------------------------
        if pfad.startswith("vorlage/erneuern/"):
            name = pfad.rsplit("/", 1)[1]
            if name not in ("gemeinden.csv", "config.toml"):
                self.dienst.meldung = f"Unbekannte Vorlage: {name}"
            else:
                import konfig as konfig_modul
                ziel, sicherung = konfig_modul.vorlage_erneuern(
                    str(k("ablage.konfig_dir")), name)
                self.dienst.meldung = (
                    f"{name} eingespielt nach {ziel}. Die bisherige Fassung liegt "
                    f"als {sicherung.name} daneben. "
                    + ("Ein Neustart des Add-ons übernimmt die neuen Werte."
                       if name == "config.toml"
                       else "Der nächste Lauf benutzt die neuen Einwohnerzahlen.")
                )
            self._weiter(self._zurueck("laeufe"))
            return

        # -- Dossier ablegen -------------------------------------------------
        if pfad.startswith("dossier/") and pfad.endswith("/ablegen"):
            objekt_id = int(pfad.split("/")[1])
            import dossier as dossier_modul
            ziel = dossier_modul.schreibe(k, ablage, objekt_id, self.dienst.modell)
            self.dienst.meldung = f"Dossier abgelegt: {ziel}"
            self._weiter(self._zurueck(f"objekt/{objekt_id}"))
            return

        self._sende(b"Nicht gefunden", "text/plain; charset=utf-8", 404)

    #: Felder, die der Nutzer nach der Akteneinsicht von Hand eintraegt.
    #: Sie kommen aus keinem Kanal - nur aus dem Gutachten oder vom Verwalter.
    MERKMALE: dict[str, str] = {
        "hausgeld": "zahl",
        "ist_miete": "zahl",
        "abt_ii": "text",
        "energieklasse": "text",
        "abgeschlossen": "wahrheit",
        "weg_protokolle_eingesehen": "wahrheit",
        "ruecklage_eingesehen": "wahrheit",
        "instandhaltungsstau": "wahrheit",
        "gutachten_gelesen": "wahrheit",
        "akteneinsicht_am": "text",
        # Berichtigungen. Ein per Suchmuster verfehlter Wert war sonst
        # unerreichbar - Grundsatz 4 laesst einen belegten Wert nicht mehr
        # durch einen schwaecher belegten ersetzen, und alle vier kommen
        # ausschliesslich aus Suchmustern.
        "verkehrswert": "zahl",
        "flaeche": "zahl",
        "baujahr": "zahl",
        "aufgehoben": "wahrheit",
    }

    def _merkmal_setzen(self, objekt_id: int, formular: dict[str, str]) -> None:
        """Traegt die von Hand erfassten Felder ein und bewertet neu."""
        ablage, k = self.dienst.ablage, self.dienst.k
        gesetzt: list[str] = []

        for feld, art in self.MERKMALE.items():
            if feld not in formular:
                continue
            roh = formular[feld].strip()
            if roh == "":
                wert = None                      # ausdrueckliches Leeren
            elif art == "zahl":
                wert = _kommazahl(roh)
                if wert is None:
                    continue
            elif art == "wahrheit":
                if roh == "unbekannt":
                    wert = None
                else:
                    wert = roh in ("ja", "1", "true")
            else:
                wert = roh
            ablage.objekt_merkmal(objekt_id, feld, wert, herkunft="handeintrag")
            gesetzt.append(feld)

        if not gesetzt:
            self.dienst.meldung = "Nichts zu übernehmen."
            return

        neu_bewerten(k, ablage, objekt_id)
        aufgaben.aktualisiere(k, ablage)
        self.dienst.meldung = (
            f"{len(gesetzt)} Feld(er) übernommen und neu gerechnet: {', '.join(gesetzt)}."
        )

    def _wege(self) -> None:
        pfad, _abfrage = self._pfad()
        praefix = self._praefix()
        ansichten = self.dienst.ansichten
        # Eine Meldung wird genau einmal gezeigt.
        meldung, self.dienst.meldung = self.dienst.meldung, None

        def seite(aktiv: str = "") -> Seite:
            return Seite(praefix, aktiv, meldung)

        if pfad in ("", "index.html"):
            self._sende(ansichten.ranking(seite("")))
        elif pfad == "handpruefung":
            self._sende(ansichten.handpruefung(seite("handpruefung")))
        elif pfad == "aufgaben":
            self._sende(ansichten.aufgaben(seite("aufgaben")))
        elif pfad == "abdeckung":
            self._sende(ansichten.abdeckung(seite("abdeckung")))
        elif pfad == "referenzwerte":
            self._sende(ansichten.referenzwerte(seite("referenzwerte")))
        elif pfad == "regeln":
            self._sende(ansichten.regeln(seite("regeln")))
        elif pfad == "laeufe":
            self._sende(ansichten.laeufe(seite("laeufe")))
        elif pfad.startswith("objekt/"):
            nummer = _objektnummer(pfad)
            if nummer is None:
                self._nicht_gefunden(pfad)
            else:
                self._sende(ansichten.objekt(seite(), nummer))
        elif pfad.startswith("dossier/"):
            nummer = _objektnummer(pfad)
            if nummer is None:
                self._nicht_gefunden(pfad)
            else:
                self._dossier(nummer)
        elif pfad.startswith("kontext/"):
            nummer = _objektnummer(pfad)
            if nummer is None:
                self._nicht_gefunden(pfad)
            else:
                self._kontext(nummer)
        elif pfad in ("diagnose", "diagnose.md", "diagnose/voll"):
            import diagnose as diagnose_modul
            text = diagnose_modul.erzeuge(
                self.dienst.k, self.dienst.ablage, voll=pfad.endswith("voll")
            )
            self._sende(text.encode("utf-8"), "text/markdown; charset=utf-8")
        elif pfad == "karte.md":
            self._sende(
                markdown_karte(self.dienst.k, self.dienst.ablage).encode("utf-8"),
                "text/markdown; charset=utf-8",
            )
        elif pfad == "gesundheit":
            self._sende(
                json.dumps({
                    "stand": "in Ordnung",
                    "zeit": datetime.now().isoformat(timespec="seconds"),
                    "letzter_fehler": self.dienst.letzter_fehler,
                }).encode("utf-8"),
                "application/json; charset=utf-8",
            )
        else:
            self._sende(
                Seite(praefix).rahmen("Nicht gefunden",
                                      '<div class="karte">Diese Seite gibt es nicht.</div>'),
                code=404,
            )

    def _dossier(self, objekt_id: int) -> None:
        import dossier as dossier_modul
        text = dossier_modul.erzeuge(self.dienst.k, self.dienst.ablage, objekt_id)
        self._sende(text.encode("utf-8"), "text/markdown; charset=utf-8")

    def _kontext(self, objekt_id: int) -> None:
        import dossier as dossier_modul
        text = dossier_modul.kontext(self.dienst.k, self.dienst.ablage, objekt_id)
        self._sende(text.encode("utf-8"), "text/markdown; charset=utf-8")

    def log_message(self, format: str, *args: Any) -> None:   # noqa: A002
        log.info("%s - %s", self.address_string(), format % args)


def starte(k: Konfig, ablage: Ablage, port: int | None = None) -> ThreadingHTTPServer:
    """Startet den Webserver. Gibt ihn zurueck, ohne zu blockieren."""
    dienst = Dienst(k, ablage)
    griff = type("GriffMitDienst", (Griff,), {"dienst": dienst})
    # port=0 heisst "such dir einen freien" - das ist keine fehlende Angabe.
    # Mit "port or ..." fiel die Null auf den festen Port zurueck, und Tests,
    # die einen freien Port erbaten, bekamen 8099 und scheiterten aneinander.
    if port is None:
        port = int(k("web.port"))
    server = ThreadingHTTPServer(("0.0.0.0", port), griff)
    threading.Thread(target=server.serve_forever, name="zvg-web", daemon=True).start()
    log.info("Oberflaeche laeuft auf Port %s", server.server_address[1])
    return server
