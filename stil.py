"""Das Stilblatt der Oberflaeche - eine einzige Zeichenkette.

Kein Framework, kein Bauschritt, keine Schriftarten aus dem Netz. Die
Anwendung laeuft offline und soll in fuenf Jahren noch starten.

Die drei Bauteile sind inhaltlich, nicht dekorativ:

  Gebotsleiste      zeigt je Objekt die Spanne zwischen gesetzlichem
                    Mindestgebot (5/10) und Hoechstgebot. Liegt das
                    Hoechstgebot LINKS vom Mindestgebot, wird die Spanne
                    schraffiert - dann gibt es im ersten Termin kein
                    zulaessiges Gebot. Das ist die Rangbegruendung ohne
                    eine gelesene Zahl.
  Hoechstgebot-     gestrichelt und ocker, solange Hausgeld und Ist-Miete
  Stempel           nicht belegt sind. Durchgezogen erst, wenn die Zahl traegt.
  Belegleiste       je erforderlicher Tatsache ein Feld: gruen belegt,
                    gestrichelt offen, rot entscheidungserheblich und offen.
"""

CSS = """
:root {
  --grund:        #faf8f4;
  --grund-tief:   #f2eee6;
  --karte:        #ffffff;
  --tinte:        #1a1c20;
  --tinte-leise:  #5d6470;
  --linie:        #ddd7cb;
  --linie-stark:  #b9b1a1;
  --belegt:       #2f6b4f;
  --belegt-grund: #e7f1eb;
  --offen:        #a8791a;
  --offen-grund:  #fbf3e0;
  --reisst:       #99302f;
  --reisst-grund: #f8e9e8;
  --schrift: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  --schrift-fest: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "DejaVu Sans Mono", monospace;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-thema="hell"]) {
    --grund:        #14161a;
    --grund-tief:   #1b1e24;
    --karte:        #1e2128;
    --tinte:        #e6e3dc;
    --tinte-leise:  #9aa2b0;
    --linie:        #2e333c;
    --linie-stark:  #454c58;
    --belegt:       #6cbf96;
    --belegt-grund: #16291f;
    --offen:        #d6a53a;
    --offen-grund:  #2a2213;
    --reisst:       #e2807c;
    --reisst-grund: #2c1817;
  }
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; padding: 0;
  background: var(--grund); color: var(--tinte);
  font-family: var(--schrift); font-size: 15px; line-height: 1.55;
}
a { color: inherit; text-decoration: underline; text-underline-offset: 2px; }
a:hover { text-decoration-thickness: 2px; }

/* ---- Aufbau ---- */
.rahmen { max-width: 1180px; margin: 0 auto; padding: 0 18px 64px; }
header.kopf {
  border-bottom: 2px solid var(--tinte); background: var(--grund);
  position: sticky; top: 0; z-index: 5;
}
.kopf-innen {
  max-width: 1180px; margin: 0 auto; padding: 14px 18px 0;
  display: flex; flex-wrap: wrap; gap: 12px; align-items: baseline;
}
.marke { font-weight: 700; font-size: 19px; letter-spacing: -0.01em; }
.marke span { font-weight: 400; color: var(--tinte-leise); font-size: 14px; margin-left: 8px; }
nav.reiter { display: flex; flex-wrap: wrap; gap: 2px; margin-left: auto; }
nav.reiter a {
  padding: 7px 13px; text-decoration: none; font-size: 14px;
  border: 1px solid transparent; border-bottom: none;
  border-radius: 5px 5px 0 0; color: var(--tinte-leise);
}
nav.reiter a:hover { background: var(--grund-tief); color: var(--tinte); }
nav.reiter a[aria-current="page"] {
  background: var(--karte); color: var(--tinte); font-weight: 600;
  border-color: var(--linie); margin-bottom: -2px; padding-bottom: 9px;
}

/* ---- Der Merksatz. Steht auf JEDER Seite. ---- */
.merksatz {
  background: var(--offen-grund); border: 1px solid var(--offen);
  border-left-width: 5px; border-radius: 4px;
  padding: 11px 15px; margin: 18px 0; font-size: 14px;
}
.merksatz strong { display: block; font-size: 15px; margin-bottom: 2px; }

.meldung {
  background: var(--belegt-grund); border: 1px solid var(--belegt);
  border-left-width: 5px; border-radius: 4px;
  padding: 10px 14px; margin: 14px 0; font-size: 14px;
}
form.reihe { display: flex; flex-wrap: wrap; gap: 9px; align-items: flex-end; }
form.reihe label { display: flex; flex-direction: column; gap: 3px;
                   font-size: 12px; color: var(--tinte-leise); }
form.reihe input, form.reihe select, form.reihe textarea {
  font: inherit; font-size: 14px; padding: 6px 9px;
  border: 1px solid var(--linie-stark); border-radius: 4px;
  background: var(--grund); color: var(--tinte); min-width: 130px;
}
form.reihe textarea { min-width: 280px; min-height: 60px; resize: vertical; }
form.reihe input:focus, form.reihe select:focus, form.reihe textarea:focus {
  outline: 2px solid var(--belegt); outline-offset: 1px;
}
.knopf.klein { padding: 3px 10px; font-size: 12.5px; }
tr.erledigt td { opacity: 0.55; }
tr.erledigt .titel-text { text-decoration: line-through; }
h1 { font-size: 25px; letter-spacing: -0.02em; margin: 24px 0 4px; font-weight: 700; }
h2 { font-size: 18px; margin: 30px 0 10px; font-weight: 650;
     border-bottom: 1px solid var(--linie); padding-bottom: 5px; }
h3 { font-size: 15px; margin: 18px 0 6px; font-weight: 650; }
.unterzeile { color: var(--tinte-leise); font-size: 14px; margin: 0 0 18px; }

/* ---- Karten und Raster ---- */
.karte {
  background: var(--karte); border: 1px solid var(--linie);
  border-radius: 7px; padding: 15px 17px; margin-bottom: 13px;
}
.raster { display: grid; gap: 13px; }
.raster.vier { grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); }
.raster.zwei { grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); }
.kennzahl .zahl { font-size: 27px; font-weight: 700; font-variant-numeric: tabular-nums;
                  letter-spacing: -0.02em; display: block; }
.kennzahl .name { color: var(--tinte-leise); font-size: 13px; text-transform: uppercase;
                  letter-spacing: 0.05em; }

/* ---- Tabellen ---- */
.tabellenrahmen { overflow-x: auto; border: 1px solid var(--linie); border-radius: 7px;
                  background: var(--karte); }
table { border-collapse: collapse; width: 100%; font-size: 14px; }
th, td { padding: 9px 11px; text-align: left; border-bottom: 1px solid var(--linie);
         vertical-align: top; }
th { font-size: 12px; text-transform: uppercase; letter-spacing: 0.05em;
     color: var(--tinte-leise); font-weight: 650; white-space: nowrap;
     background: var(--grund-tief); position: sticky; top: 0; }
tbody tr:last-child td { border-bottom: none; }
tbody tr:hover { background: var(--grund-tief); }
td.zahl, th.zahl { text-align: right; font-variant-numeric: tabular-nums;
                   font-family: var(--schrift-fest); white-space: nowrap; }
.leer { color: var(--tinte-leise); font-style: italic; }

/* ---- Bauteil 1: die Gebotsleiste ---- */
.gebotsleiste { --boden: 50%; --hoechst: 70%; margin: 6px 0 2px; }
.gebotsleiste .bahn {
  position: relative; height: 22px; background: var(--grund-tief);
  border: 1px solid var(--linie); border-radius: 3px; overflow: hidden;
}
.gebotsleiste .spanne {
  position: absolute; top: 0; bottom: 0;
  left: var(--boden); width: calc(var(--hoechst) - var(--boden));
  background: var(--belegt-grund); border-left: 2px solid var(--belegt);
}
/* Hoechstgebot LINKS vom Mindestgebot: kein zulaessiges Gebot im ersten Termin. */
.gebotsleiste.unmoeglich .spanne {
  left: var(--hoechst); width: calc(var(--boden) - var(--hoechst));
  border-left: 2px solid var(--reisst); background: var(--reisst-grund);
  background-image: repeating-linear-gradient(45deg,
      transparent, transparent 4px,
      color-mix(in srgb, var(--reisst) 45%, transparent) 4px,
      color-mix(in srgb, var(--reisst) 45%, transparent) 7px);
}
.gebotsleiste .marke-boden, .gebotsleiste .marke-hoechst {
  position: absolute; top: -2px; bottom: -2px; width: 2px;
}
.gebotsleiste .marke-boden { left: var(--boden); background: var(--tinte); }
.gebotsleiste .marke-hoechst { left: var(--hoechst); background: var(--belegt); }
.gebotsleiste.unmoeglich .marke-hoechst { background: var(--reisst); }
.gebotsleiste .beschriftung {
  display: flex; justify-content: space-between; font-size: 11.5px;
  color: var(--tinte-leise); margin-top: 3px; font-variant-numeric: tabular-nums;
}

/* ---- Bauteil 2: der Hoechstgebot-Stempel ---- */
.stempel {
  display: inline-block; padding: 5px 13px; border-radius: 4px;
  font-family: var(--schrift-fest); font-size: 16px; font-weight: 700;
  font-variant-numeric: tabular-nums;
  border: 2px solid var(--belegt); color: var(--belegt);
  background: var(--belegt-grund);
}
/* Gestrichelt und ocker, solange Hausgeld und Ist-Miete nicht belegt sind. */
.stempel.traegt-nicht {
  border-style: dashed; border-color: var(--offen);
  color: var(--offen); background: var(--offen-grund);
}
.stempel-hinweis { font-size: 12px; color: var(--offen); margin-top: 4px; }

/* ---- Bauteil 3: die Belegleiste ---- */
.belegleiste { display: flex; flex-wrap: wrap; gap: 5px; margin: 8px 0; }
.beleg {
  font-size: 11.5px; padding: 3px 9px; border-radius: 3px;
  border: 1.5px solid var(--belegt); color: var(--belegt);
  background: var(--belegt-grund); white-space: nowrap;
}
.beleg.offen {
  border-style: dashed; border-color: var(--linie-stark);
  color: var(--tinte-leise); background: transparent;
}
.beleg.erheblich {
  border-style: dashed; border-color: var(--reisst);
  color: var(--reisst); background: var(--reisst-grund); font-weight: 600;
}

/* ---- Kaskade, Regel fuer Regel ---- */
.kaskade { list-style: none; padding: 0; margin: 0; }
.kaskade li {
  display: grid; grid-template-columns: 26px 62px 1fr; gap: 10px;
  padding: 8px 0; border-bottom: 1px solid var(--linie); align-items: start;
}
.kaskade li:last-child { border-bottom: none; }
.kaskade .zeichen { font-family: var(--schrift-fest); font-weight: 700; text-align: center; }
.kaskade .regel { font-weight: 650; font-family: var(--schrift-fest); font-size: 13px; }
.kaskade .erfuellt .zeichen { color: var(--belegt); }
.kaskade .verletzt .zeichen { color: var(--reisst); }
.kaskade .offen .zeichen    { color: var(--offen); }
.kaskade .warnung .zeichen  { color: var(--offen); }
.kaskade .na .zeichen       { color: var(--tinte-leise); }
.kaskade .titel { font-size: 13px; color: var(--tinte-leise); }

/* ---- Kleinteile ---- */
.marker { display: inline-block; font-size: 11px; padding: 2px 7px; border-radius: 10px;
          border: 1px solid var(--linie-stark); color: var(--tinte-leise); white-space: nowrap; }
.marker.treffer      { border-color: var(--belegt); color: var(--belegt); background: var(--belegt-grund); }
.marker.beobachten   { border-color: var(--offen);  color: var(--offen);  background: var(--offen-grund); }
.marker.unvollstaendig { border-color: var(--linie-stark); }
.marker.abgelehnt    { border-color: var(--reisst); color: var(--reisst); background: var(--reisst-grund); }
.quelle { font-size: 11px; color: var(--tinte-leise); font-family: var(--schrift-fest); }
.quelle.ungeprueft { color: var(--offen); }
.zitat {
  border-left: 3px solid var(--linie-stark); padding: 4px 0 4px 12px;
  margin: 6px 0; color: var(--tinte-leise); font-size: 13.5px; font-style: italic;
}
details { border: 1px solid var(--linie); border-radius: 6px; padding: 9px 13px;
          margin-bottom: 9px; background: var(--karte); }
details[open] { padding-bottom: 13px; }
summary { cursor: pointer; font-weight: 600; font-size: 14px; }
.knopf {
  display: inline-block; padding: 7px 15px; border: 1px solid var(--linie-stark);
  border-radius: 5px; background: var(--karte); color: var(--tinte);
  text-decoration: none; font-size: 14px; font-weight: 550; cursor: pointer;
}
.knopf:hover { background: var(--grund-tief); }
.knopf.stark { background: var(--tinte); color: var(--grund); border-color: var(--tinte); }
.balken { height: 7px; background: var(--grund-tief); border-radius: 4px; overflow: hidden;
          border: 1px solid var(--linie); }
.balken > i { display: block; height: 100%; background: var(--belegt); }
footer.fuss { border-top: 1px solid var(--linie); margin-top: 40px; padding-top: 14px;
              color: var(--tinte-leise); font-size: 12.5px; }
.warnung-kasten { background: var(--reisst-grund); border: 1px solid var(--reisst);
                  border-left-width: 5px; border-radius: 4px; padding: 10px 14px;
                  margin: 12px 0; font-size: 14px; }
@media (max-width: 620px) {
  .kopf-innen { flex-direction: column; align-items: stretch; }
  nav.reiter { margin-left: 0; }
  h1 { font-size: 21px; }
}
@media print {
  header.kopf, nav.reiter, .knopf { display: none; }
  body { background: #fff; color: #000; font-size: 11pt; }
  .karte, .tabellenrahmen { border-color: #999; break-inside: avoid; }
}
"""
