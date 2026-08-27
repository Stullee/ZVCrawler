# ZVG-Assistent

Sichtet täglich Zwangsversteigerungstermine in Sachsen, Sachsen-Anhalt,
Thüringen, Brandenburg und Mecklenburg-Vorpommern, liest Exposé-PDFs aus,
rechnet gegen ein festes Regelwerk und führt Aufgaben, Referenzwerte und
Entscheidungen.

> **Sie entscheidet nichts.** Hausgeld, Abteilung II und die WEG-Protokolle
> stehen ausschließlich im Verkehrswertgutachten, das meist nur vor Ort beim
> Amtsgericht einzusehen ist. Das bleibt Handarbeit — und die Anwendung sagt
> das auf jeder Seite.
>
> **Kein Gebot ohne Akteneinsicht.**

## Die fünf Grundsätze

1. **Fehlende Angaben führen nie zur Ablehnung.** Kein Verkehrswert, keine
   Einwohnerzahl, keine Objektart → Status `unvollstaendig` und ab in die
   Handprüfung. Wer Lücken als Nein liest, filtert den Kanal statt den Markt.
2. **Nie raten.** Kein Feld wird geschätzt, interpoliert oder von einem
   ähnlichen Objekt übernommen. Fehlt es, ist es `None`. Jede angezeigte Zahl
   trägt ihre Herkunft.
3. **Alle Schwellenwerte stehen in `config.toml`**, keiner im Code. Eine
   Regeländerung ist eine Konfigurationsänderung.
4. **Jede belegte Zahl schlägt jede geschätzte.**
5. **Die Anwendung hängt nicht von Home Assistant ab.** Sie ist ein
   gewöhnlicher Docker-Dienst mit eigener Oberfläche; das Add-on ist nur die
   Verpackung. Alle HA-Aufrufe liegen gekapselt in `ha_client.py`.

## Schnellstart

### Als Home-Assistant-Add-on (HA OS oder Supervised)

1. **Einstellungen → Add-ons → Add-on-Store → ⋮ → Repositories**, dann
   `https://github.com/Stullee/ZVCrawler` hinzufügen.
2. **ZVG-Assistent** installieren.
3. Unter **Konfiguration** eine echte `kontakt`-Adresse eintragen. Ohne sie
   startet die Oberfläche, es wird aber nichts abgerufen.
4. Starten. In der Seitenleiste erscheint **ZVG**.

Ausführlich: [`ha-addons/zvgsweep/DOCS.md`](ha-addons/zvgsweep/DOCS.md).

### Ohne Home Assistant

```bash
docker build -t zvgsweep .
docker run -d --name zvgsweep -p 8099:8099 \
  -v "$PWD/zvg-konfig:/config/zvg" \
  -v "$PWD/zvg-daten:/data" \
  -v "$PWD/zvg-berichte:/share/zvg" \
  -e ZVG_KONTAKT="deine@adresse.example" \
  zvgsweep
```

Oder ganz ohne Docker — es genügt Python 3.11 und `poppler-utils`:

```bash
python3 dienst.py --konfig config.toml --datenbank ./zvg.sqlite3 --port 8099
python3 zvgsweep.py --einmal            # ein Lauf, dann Schluss
```

## Aufbau

| Datei | Rolle |
|---|---|
| `config.toml` | **Das Regelwerk.** Alle Schwellenwerte, keiner im Code. |
| `konfig.py` | Lädt die Konfiguration, bildet die Prüfsumme, führt Regelstände. |
| `regeln.py` | Rechenkern: GIK, Höchstgebot, Rendite, Bodenmiete, B.1 bis B.10. |
| `parse.py` | Trefferliste (JSON zuerst, HTML als Rückfall) und die Suchmuster fürs Gutachten. |
| `gutachten.py` | Phase 2: `pdftotext`, dann Muster, dann Modell — mit Zitatpflicht. |
| `llm.py` | Anthropic-Schnittstelle. Gekapselt, abschaltbar. |
| `db.py` | SQLite-Ablage mit `quelle_je_feld` und `ist_belegt`. |
| `zvgsweep.py` | Der Suchlauf über die fünf Länder. |
| `aufgaben.py` | Fristen, die sich aus Terminen ergeben. |
| `dossier.py` | Terminsdossier als Markdown, dazu die Kontext-Ausgabe. |
| `ha_client.py` | **Alle** Home-Assistant-Aufrufe — und nur hier. |
| `git_ablage.py` | `/config/zvg` als Git-Repository mit selbsttätigen Commits. |
| `web.py`, `stil.py` | Oberfläche. Serverseitig gerendert, kein Framework, kein Bauschritt. |
| `anreicherung.py` | Detailseiten und Exposé-PDFs holen und auswerten. |
| `dienst.py` | Der Dauerdienst: Oberfläche plus Zeitplan. |
| `diagnose.py` | Selbstprüfung und Diagnosebericht zum Weitergeben. |
| `gemeinden.csv` | Amtliche Einwohnerzahlen für B.6, 2.376 Gemeinden. |
| `gemeinden_import.py` | Setzt das amtliche Verzeichnis (GV100AD) in `gemeinden.csv` um. |
| `ha-addons/zvgsweep/` | Die Add-on-Verpackung. |
| `exposes/` | Die Testexemplare für den Gutachtenleser. |

## Einwohnerzahlen

`gemeinden.csv` enthält 2.376 Gemeinden der fünf Suchbundesländer mit den
**amtlichen** Einwohnerzahlen des Statistischen Bundesamtes (GV-ISys, Auszug
GV100AD, Gebietsstand 31.08.2026). Die Anwendung führt sie als Herkunft
`amtlich` und weist sie als belegt aus.

Neuen Gebietsstand einspielen:

```bash
python3 gemeinden_import.py amtlich/GV100AD_<datum>.txt
```

Ein **fehlender** Ort führt nie zur Ablehnung — B.6 bleibt offen und das
Objekt geht in die Handprüfung. Dasselbe bei **mehrdeutigen** Namen:
„Neustadt" gibt es mehrfach, und geraten wird nicht.

Die Schreibweisen der Trefferlisten weichen vom Register ab; der Nachschlag
erkennt `Chemnitz` ↔ `Chemnitz, Stadt`, `Goerlitz` ↔ `Görlitz`,
`Halle` ↔ `Halle (Saale)`, `Wittenberg` ↔ `Lutherstadt Wittenberg`. Umlaute
werden dabei **nicht** gefaltet, sondern in beiden Schreibweisen geführt —
eine Faltung `ue → u` machte aus *Plauen* ein *Plaun*.

## Das Regelwerk

```
Kassengrenze      40.000 € Eigenkapital − 9.000 € Mindestreserve = 31.000 €
Nebenkosten       TH/ST: 7,0 % über 20.000 € · 7,5 % von 10–20.000 € · 7,9 % darunter
                  Sachsen jeweils +0,5 PP (Grunderwerbsteuer 5,5 %)
Hausgeldvorrecht  5 % des Verkehrswerts (§ 10 I Nr. 2 ZVG), nur bei Wohnungseigentum
GIK               Gebot × (1 + Nebenkostensatz) + Sanierungspuffer + Hausgeldvorrecht
Rendite           Jahreskaltmiete × (1 − b) ÷ GIK
Sanierungspuffer  3.000 € · 6.000 € bei belegtem Stau · ×1,25 Denkmal
                  ×2,0 wenn keine Innenbesichtigung stattfand
§ 85a ZVG         im ersten Termin kein Zuschlag unter 5/10 des Verkehrswerts
§ 74a ZVG         unter 7/10 kann ein nicht gedeckter Berechtigter die Versagung beantragen
```

**B.1 ist eine offene Entscheidung des Nutzers.** An vier belegten
Datenpunkten (Hausgeld 4,27–6,28 €/m²) lehnt die Regel das gesamte
Suchsegment ab, weil sie Hausgeld einschließlich umlagefähiger Heizkosten
gegen die Kaltmiete stellt. Sie läuft deshalb als **Warnflagge**, nicht als
Ausschluss — umstellbar in `config.toml` unter `[regeln.b1] modus`.

## Dossiers, Aufgaben, Entscheidungen

**Dossier.** Aus Datenbank plus Vorlage entsteht ein Markdown mit dreizehn
Abschnitten, das man ausdruckt und mit ins Gericht nimmt. Zwei Vorgaben
sind nicht verhandelbar: Das Höchstgebotsfeld in Abschnitt 0 bleibt **leer**,
solange Hausgeld und Ist-Miete nicht belegt sind — mit dem Vermerk, dass es
nach der Akteneinsicht von Hand einzutragen ist. Und jede Zahl in Abschnitt 2
trägt ihre Quelle.

Abschnitt 4 spannt eine **Gebotsstaffel über beide Achsen**: Gebotshöhen
gegen Mietansätze, in jeder Zelle die Rendite. Sie behauptet nichts über die
Miete des Objekts — sie sagt, was bei welcher Miete herauskäme. Ist eine
Miete belegt, ist ihre Spalte gekennzeichnet.

Die Fließtexte in den Abschnitten 5 und 11 kommen vom Sprachmodell, gespeist
**ausschließlich** aus Datenbankfeldern und wörtlichen Gutachtenzitaten. Jede
Aussage muss auf ein benanntes Feld oder ein im Text auffindbares Zitat
zurückführbar sein; was das nicht ist, wird verworfen und gezählt. Ohne
Modell bleibt das Dossier bei den belegten Tatsachen.

**Aufgaben.** Fristen wandern mit dem Kalender, nicht mit dem Suchlauf: eine
Akteneinsicht entsteht, sobald der Termin näher als 30 Tage ist. Das Abhaken
der Akteneinsicht setzt am Objekt fest, dass das Gutachten gelesen ist — und
erzeugt damit die Aufgabe, die WEG-Protokolle anzufordern. Ein **abgelehntes**
Objekt erzeugt keine Aufgaben; bei rund 800 Terminen täglich wäre die Liste
sonst unbrauchbar.

**Nach der Akteneinsicht eintragen.** Hausgeld, Abteilung II, Rücklage und
Abgeschlossenheit stehen in keinem Kanal — sie kommen aus dem Gutachten oder
vom Verwalter. Die Objektansicht hat dafür ein Formular; was dort eingetragen
wird, gilt als Handeintrag, schlägt jede Schätzung und löst eine neue
Berechnung aus. Erfahrungsgemäß **verschlechtert** das ein Objekt: ein
eingetragenes Hausgeld hebt die gerechnete Bewirtschaftungsquote und senkt
Rendite und Höchstgebot.

**Entscheidungen** werden festgehalten, ändern aber nichts. Wer eine Regel
ändern will, zieht sie danach in `config.toml` nach — erst das erzeugt einen
neuen Regelstand und zeigt, welche früheren Ablehnungen dadurch kippen.

## Anreicherung: von der Liste zum Gutachten

Die Trefferliste führt weder Wohnfläche noch Miete noch Hausgeld — das ist
am Feldbestand der Quelle ablesbar, den der Diagnosebericht mitschreibt. Der
Weg dahin geht über die Detailseite zu den angehängten PDFs und von dort
durch den Gutachtenleser.

**Falle 1 ist dabei die tragende Vorschrift.** Von der Detailseite werden
ausschließlich die **Dateiverweise** und das **wörtliche Gutachtenzitat**
übernommen. Der KI-Analyse-Block ist teilweise Attrappe — drei belegte
Falschangaben, dazu auf jeder Seite „Bürofläche 85 m²" und „Anzahl der
Schlafzimmer: 85". Jede Zahl kommt aus dem PDF, keine von der Seite. Ein
Test hält das fest: die Attrappe 85 m² darf nicht durchkommen, die echten
69,32 m² schon.

Abgerufen wird nur, was noch im Rennen ist — ein abgelehntes Objekt
rechtfertigt keinen weiteren Abruf, und bei rund 800 Terminen täglich wäre
alles andere reine Netzlast. Grenzen in `config.toml` unter
`[sweep.detail]` und `[gutachten.abruf]`; `robots.txt` und der Abstand von
1,5 Sekunden gelten auch hier.

### Was in den Dateien wirklich steht

Jede geholte Datei wird eingeordnet, bevor ein Wert aus ihr übernommen wird:

| Art | Woran erkannt | Herkunft der Felder |
|---|---|---|
| Verkehrswertgutachten | „Wertermittlungsstichtag", „Ertragswertverfahren", § 194 BauGB | `gutachten` |
| Terminsbestimmung | „Im Wege der Zwangsvollstreckung soll", „Aufforderung zur Anmeldung" | `expose` |
| Exposé | „Exposé", „Objektbeschreibung" | `expose` |
| unbekannt | kein Kennzeichen — meist ein Bild-PDF ohne Textebene | `expose` |

Das ist keine Förmelei. Die frei angehängten Dateien sind **fast nie das
Verkehrswertgutachten** — das liegt beim Amtsgericht aus. Ohne diese
Unterscheidung behauptete jeder gelesene Wert die stärkste Herkunft, auch
wenn er aus einer Bekanntmachung stammte, und eine dünne Ausbeute läse sich
wie ein Versagen des Lesers statt wie das, was sie ist.

Gegen die fünf vorliegenden Dateien geprüft: Hameln und Plauen sind
Vollgutachten (5 und 10 Felder), Altenburg und Chemnitz kurze Exposés (4 und
8 Felder), Greiz ein reines Bild — **null Felder**, weil ohne Textebene kein
Suchmuster greifen kann. Der Diagnosebericht zählt beides getrennt: Dateien
je Art, und Dateien ohne Textebene.

## Zweite Quelle: das amtliche Justizportal

Die erste Quelle ist die Aufbereitung eines Portalbetreibers. **zvg-portal.de
ist die Bekanntmachung des Gerichts selbst** — und dort steht, was uns fehlt:
der Termin mit **Uhrzeit** (ohne die fährt niemand hin), der festgesetzte
Verkehrswert, die Grundbuchangaben und die Objektbeschreibung des Gerichts.
Bei vielen Gerichten hängt dort auch das Gutachten.

Werte von dort tragen die Herkunft `amtlich` und schlagen damit die
Trefferliste (Grundsatz 4). Genau das ist gewollt, wenn beide Quellen
verschiedene Termine oder Verkehrswerte nennen.

Die Objektbeschreibung des Gerichts ist amtlicher Text und **kein
KI-Erzeugnis** — anders als bei der ersten Quelle darf sie ausgewertet
werden. Die Suchmuster laufen darüber, mit derselben Prüfung wie überall: ein
Feld ohne auffindbares wörtliches Zitat fällt weg.

### Sie ist im Auslieferungszustand abgeschaltet

Das ist keine Vorsicht, sondern § 13 des Projektauftrags: `robots.txt` wird
**vor dem ersten Lauf** geprüft und respektiert. Untersagt sie den Zugriff,
bleibt die Anbindung aus.

```bash
python3 erkunde_portal.py --land sachsen-anhalt
```

Das Werkzeug tut drei Dinge und bricht nach jedem Schritt ab, der schiefgeht:

1. `robots.txt` holen und **auswerten**. Untersagt sie den Zugriff, endet es
   hier — mit einer Meldung, die genau das sagt.
2. Eine Trefferliste holen und den Parser darüber laufen lassen.
3. Einen Bericht über die **Bauform** der Seite schreiben: welche
   Beschriftungen vorkommen, wie viele Tabellenzeilen es gibt, wie eine Zeile
   aussieht. Damit lässt sich der Parser nachziehen, ohne dass jemand die
   Seite selbst sehen muss.

Erst wenn dieser Bericht sagt *der Zugriff ist erlaubt* und der Parser trifft,
wird in `config.toml` unter `[sweep.quellen.zvgportal]` `aktiv = true` gesetzt.

Der Parser arbeitet **nicht über feste Spaltenpositionen**, sondern über
Beschriftungen im Text (`Aktenzeichen:`, `Verkehrswert:`). Eine Tabellenspalte
verschiebt sich beim nächsten Umbau der Seite, eine Beschriftung nicht.

## Diagnose

Wenn etwas nicht stimmt, erzeugt die Anwendung einen Bericht, den man
weitergeben kann — an den Entwickler oder in ein Gespräch mit einem
Sprachmodell:

```bash
python3 diagnose.py                     # knapp
python3 diagnose.py --voll              # mit Objektstichprobe
python3 diagnose.py --datei bericht.md
```

In der Oberfläche liegt derselbe Bericht unter **Läufe → Diagnosebericht**.

Er trennt dabei Befunde, die sich leicht verwechseln lassen:

- **„kam nie an"** zerfällt in drei Fälle — die Trefferliste führt das Feld
  gar nicht (Fläche, Dateiverweise), sie führt keinen Schlüssel, den der
  Parser liest, oder der Schlüssel war da und sein Rohwert kam nicht durch.
  Im letzten Fall steht der Rohwert dabei: `verkehrswert_zahl=0` erklärt in
  einer Zeile, warum ein Bundesland ohne Verkehrswerte dasteht.
- **Schlüssel, die niemand liest** — steht dort ein brauchbarer Name, fehlt
  er in `FELD_ALIASE` in `parse.py`. Das ist ein Fehler des Parsers, nicht
  der Quelle.
- **„offen" gegen „kein Gebot"** — im ersten Fall wurde nicht gerechnet
  (kein Verkehrswert), im zweiten wurde gerechnet und das Ergebnis ist ein
  Nein.
- **gefunden gegen verworfen** — ein verworfenes Feld stand da, aber sein
  wörtliches Zitat war im Text nicht auffindbar oder der Wert lag außerhalb
  von `[gutachten.grenzen]`.

Er schüttet nicht nur Zahlen aus, sondern **prüft**: ist `pdftotext` da, ist
eine echte Kontaktadresse gesetzt, ist die Datenbank beschreibbar, welche
Nebenkostensätze sind nicht belegt, wie alt ist das Gemeindeverzeichnis, was
fehlt den Objekten am häufigsten. Dazu die Warnungen und Fehler seit dem
Start — ohne die stünde dort nur, *dass* etwas schieflief, nicht was.

**Was nie hineinkommt:** der Anthropic-Schlüssel, der Supervisor-Token, und
alles andere, was wie ein Zugangsschlüssel aussieht. Vermerkt wird nur, *ob*
etwas gesetzt ist; die Kontaktadresse erscheint verkürzt. Alles im Freitext,
das einem Schlüssel ähnelt, wird verdeckt. Jeder Abschnitt scheitert für
sich — ein Bericht, der an einer kaputten Tabelle abstürzt, wäre gerade dann
nutzlos, wenn man ihn braucht.

### Veraltete Vorlagen

Dateien unter `/config/zvg/` werden von einem Update **absichtlich nie**
überschrieben, sonst gingen eigene Änderungen verloren. Der Preis: wer früh
installiert hat, behält eine veraltete Fassung, ohne es zu merken. Der
Diagnosebericht erkennt das und nennt die bessere mitgelieferte Fassung; unter
**Läufe → Mitgelieferte Vorlagen einspielen** lässt sie sich übernehmen. Die
bisherige wird als `<name>.vorher-<datum>` danebengelegt, nicht weggeworfen.

## Tests

```bash
python3 -m unittest -v
```

361 Tests, nur Standardbibliothek. Darunter alle sieben von Hand
nachgerechneten Fälle des Regelwerks (Altenburg, Chemnitz, Plauen, Görlitz,
Greiz, Oschersleben, VW-Obergrenzen), die Trennung von Aktenzeichen und
angeklebtem Preis, und die vier Exposés — **einschließlich der Fälle, in
denen `None` das richtige Ergebnis ist.**

Die erwarteten Werte in `test_regeln.py` sind von Hand nachgerechnet und
belegt. **Sie werden nicht geändert.** Weicht der Code ab, ist der Code falsch.

## Anstand und Recht

Ein Abruf alle 1,5 Sekunden. Echter User-Agent mit Kontaktadresse aus den
Optionen. **`robots.txt` wird vor jedem Lauf geprüft und respektiert** —
untersagt sie den Zugriff, bricht der Lauf ab und sagt es. Nur öffentlich
zugängliche Trefferlisten und die frei angehängten PDFs, keine
Premium-Inhalte. Alle Ergebnisse bleiben lokal.

**Ausnahme, wenn `[llm] aktiv = true`:** Dann werden Gutachtentexte und — bei
Bild-PDFs ohne Textebene — die PDFs selbst an die Anthropic-API übertragen,
um die Felder auszulesen, die die Suchmuster nicht finden. Voreinstellung im
Add-on ist **aus**.

## Was hier bewusst fehlt

**Keinen Score und keine Ampelfarbe, die Kaufreife suggeriert.** Genau das
machen die kommerziellen Anbieter, und genau da liegt ihr Fehler: Sie messen
gegen den Verkehrswert — der in der Zwangsversteigerung bereits das Ergebnis
der Mängelbewertung ist. Wer darauf eine Note setzt, misst den Mangel und
nennt ihn Chance.

Keine Gebotsautomatik, keine Erinnerungsketten mit Countdown-Charakter, keine
Zahlungsvorgänge, keine Zugangsdaten, keine Korrespondenz mit Gerichten.
Keine Weboberfläche nach außen, keine Datenweitergabe.

## Haftungsausschluss

Diese Anwendung ist eine Rechenhilfe, keine Beratung. Sie ersetzt weder die
Akteneinsicht noch eine Rechts- oder Steuerberatung. Alle Angaben ohne Gewähr.
