"""Anthropic-Schnittstelle.

Zwei Aufgaben:

  1. Feldextraktion aus Gutachten-PDFs (Phase 2). Wo die Suchmuster in
     parse.py nicht greifen, ein Modellaufruf je PDF, der genau die
     gesuchten Felder als JSON liefert - mit der ausdruecklichen Anweisung,
     null zu liefern statt zu raten, und zu jedem Wert die Fundstelle als
     woertliches Zitat. Ein Feld ohne Zitat wird verworfen.

  2. Fliesstexte fuer die Dossiers - Risiken und Einordnungen. Gespeist
     ausschliesslich aus Datenbankfeldern und woertlichen Gutachtenzitaten.
     Nichts hinzuerfinden, jede Aussage auf ein Feld oder ein Zitat
     zurueckfuehrbar.

DATENSCHUTZ: Ist [llm] aktiv, werden Gutachtentext und - bei Bild-PDFs -
das PDF selbst an die Anthropic-API uebertragen. Alles andere bleibt lokal.
Wer das nicht will, setzt aktiv = false; dann arbeitet der Gutachtenleser
nur mit den Suchmustern.

Der Schluessel steht NICHT in config.toml, sondern in ANTHROPIC_API_KEY.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from konfig import Konfig

log = logging.getLogger("zvg.llm")

try:                                  # Das Paket ist optional.
    import anthropic
except ImportError:                   # pragma: no cover
    anthropic = None                  # type: ignore[assignment]


class LLMFehler(Exception):
    """Der Modellaufruf ist gescheitert. Der Aufrufer faellt auf die Muster zurueck."""


class LLMVerweigert(LLMFehler):
    """Das Modell hat die Anfrage abgelehnt (stop_reason 'refusal')."""


@dataclass
class Antwort:
    daten: dict[str, Any] | None
    text: str
    modell: str
    stop_reason: str
    eingabe_tokens: int = 0
    ausgabe_tokens: int = 0
    hinweise: list[str] = field(default_factory=list)


class Modell:
    """Duenne Huelle um den Anthropic-Client.

    Alles, was mit dem Modell zu tun hat, laeuft hier durch - so bleibt der
    Rest der Anwendung ohne Netzabhaengigkeit lauffaehig.
    """

    def __init__(self, k: Konfig, schluessel: str | None = None) -> None:
        self.k = k
        self.modell = str(k("llm.modell"))
        self.modell_ersatz = str(k("llm.modell_ersatz", ""))
        self.max_tokens = int(k("llm.max_tokens"))
        self._schluessel = schluessel or os.environ.get("ANTHROPIC_API_KEY") or ""
        self._client: Any | None = None

    # -- Verfuegbarkeit -----------------------------------------------------

    @property
    def eingeschaltet(self) -> bool:
        return bool(self.k("llm.aktiv", False))

    @property
    def verfuegbar(self) -> bool:
        """Nur wenn eingeschaltet, Paket vorhanden UND ein Schluessel gesetzt ist."""
        return self.eingeschaltet and anthropic is not None and bool(self._schluessel)

    def grund_der_nichtverfuegbarkeit(self) -> str | None:
        if not self.eingeschaltet:
            return "In config.toml ist [llm] aktiv = false gesetzt."
        if anthropic is None:
            return "Das Paket 'anthropic' ist nicht installiert."
        if not self._schluessel:
            return "ANTHROPIC_API_KEY ist nicht gesetzt."
        return None

    @property
    def client(self) -> Any:
        if self._client is None:
            if anthropic is None:
                raise LLMFehler("Das Paket 'anthropic' ist nicht installiert.")
            if not self._schluessel:
                raise LLMFehler("ANTHROPIC_API_KEY ist nicht gesetzt.")
            self._client = anthropic.Anthropic(
                api_key=self._schluessel,
                timeout=float(self.k("llm.zeitueberschreitung", 600)),
                max_retries=int(self.k("llm.max_wiederholungen", 2)),
            )
        return self._client

    # -- Aufrufe ------------------------------------------------------------

    def frage_struktur(
        self,
        *,
        system: str,
        inhalt: list[dict[str, Any]],
        schema: dict[str, Any],
        aufwand: str | None = None,
    ) -> Antwort:
        """Ein Aufruf, der ein JSON-Gebilde nach 'schema' zurueckgibt.

        Der Bauplan wird ueber output_config.format erzwungen - das Modell
        kann gar nichts anderes liefern als die vereinbarte Struktur.
        """
        return self._ruf(
            system=system,
            inhalt=inhalt,
            aufwand=aufwand or str(self.k("llm.aufwand_extraktion")),
            zusatz={"output_config": {
                "format": {"type": "json_schema", "schema": schema},
                "effort": aufwand or str(self.k("llm.aufwand_extraktion")),
            }},
            als_json=True,
        )

    def frage_text(
        self,
        *,
        system: str,
        inhalt: list[dict[str, Any]] | str,
        aufwand: str | None = None,
        max_tokens: int | None = None,
    ) -> Antwort:
        """Ein Aufruf, der Fliesstext zurueckgibt."""
        if isinstance(inhalt, str):
            inhalt = [{"type": "text", "text": inhalt}]
        return self._ruf(
            system=system,
            inhalt=inhalt,
            aufwand=aufwand or str(self.k("llm.aufwand_fliesstext")),
            zusatz={"output_config": {"effort": aufwand or str(self.k("llm.aufwand_fliesstext"))}},
            als_json=False,
            max_tokens=max_tokens,
        )

    def _ruf(
        self,
        *,
        system: str,
        inhalt: list[dict[str, Any]],
        aufwand: str,
        zusatz: dict[str, Any],
        als_json: bool,
        max_tokens: int | None = None,
        modell: str | None = None,
        _zweiter_versuch: bool = False,
    ) -> Antwort:
        if anthropic is None:
            raise LLMFehler("Das Paket 'anthropic' ist nicht installiert.")

        verwendet = modell or self.modell
        grenze = max_tokens or self.max_tokens
        hinweise: list[str] = []

        anfrage: dict[str, Any] = {
            "model": verwendet,
            "max_tokens": grenze,
            "system": system,
            "messages": [{"role": "user", "content": inhalt}],
            **zusatz,
        }
        if str(self.k("llm.denken", "adaptive")) == "adaptive":
            anfrage["thinking"] = {"type": "adaptive"}

        try:
            # Ueber den Strom, damit grosse Gutachten keine Zeitueberschreitung
            # ausloesen.
            with self.client.messages.stream(**anfrage) as strom:
                nachricht = strom.get_final_message()
        except anthropic.NotFoundError as fehler:
            raise LLMFehler(f"Modell '{verwendet}' nicht gefunden: {fehler}") from fehler
        except anthropic.AuthenticationError as fehler:
            raise LLMFehler(f"ANTHROPIC_API_KEY wird nicht angenommen: {fehler}") from fehler
        except anthropic.PermissionDeniedError as fehler:
            raise LLMFehler(f"Zugriff verweigert: {fehler}") from fehler
        except anthropic.RateLimitError as fehler:
            raise LLMFehler(f"Zugriffsgrenze erreicht: {fehler}") from fehler
        except anthropic.BadRequestError as fehler:
            raise LLMFehler(f"Anfrage abgelehnt: {fehler}") from fehler
        except anthropic.APIConnectionError as fehler:
            raise LLMFehler(f"Keine Verbindung zur API: {fehler}") from fehler
        except anthropic.APIStatusError as fehler:              # alles Uebrige
            raise LLMFehler(f"API-Fehler {fehler.status_code}: {fehler}") from fehler

        stop = getattr(nachricht, "stop_reason", "") or ""

        # Sicherheitsklassifikatoren koennen ablehnen. Das ist kein Ausnahme-
        # fall der Bibliothek, sondern ein regulaerer Antwortgrund.
        if stop == "refusal":
            grund = getattr(getattr(nachricht, "stop_details", None), "explanation", "") or ""
            if self.modell_ersatz and not _zweiter_versuch and verwendet != self.modell_ersatz:
                log.warning("Modell hat abgelehnt (%s), Versuch mit %s", grund, self.modell_ersatz)
                antwort = self._ruf(
                    system=system, inhalt=inhalt, aufwand=aufwand, zusatz=zusatz,
                    als_json=als_json, max_tokens=max_tokens,
                    modell=self.modell_ersatz, _zweiter_versuch=True,
                )
                antwort.hinweise.append(f"Erstes Modell hat abgelehnt: {grund}")
                return antwort
            raise LLMVerweigert(f"Das Modell hat die Anfrage abgelehnt: {grund}")

        text = "".join(
            block.text for block in nachricht.content if getattr(block, "type", "") == "text"
        )
        if stop == "max_tokens":
            hinweise.append(
                "Die Antwort wurde an der Token-Grenze abgeschnitten. "
                "llm.max_tokens in config.toml erhoehen."
            )

        daten: dict[str, Any] | None = None
        if als_json and text.strip():
            try:
                geladen = json.loads(text)
                daten = geladen if isinstance(geladen, dict) else {"wert": geladen}
            except json.JSONDecodeError as fehler:
                raise LLMFehler(f"Antwort ist kein gueltiges JSON: {fehler}") from fehler

        nutzung = getattr(nachricht, "usage", None)
        return Antwort(
            daten=daten,
            text=text,
            modell=verwendet,
            stop_reason=stop,
            eingabe_tokens=getattr(nutzung, "input_tokens", 0) or 0,
            ausgabe_tokens=getattr(nutzung, "output_tokens", 0) or 0,
            hinweise=hinweise,
        )


# ---------------------------------------------------------------------------
#  Bausteine fuer die Nachricht
# ---------------------------------------------------------------------------


def pdf_block(pfad: str | Path) -> dict[str, Any]:
    """Ein PDF als Dokumentblock.

    Noetig bei Bild-PDFs ohne Textebene - Greiz ist so eines. Dort kann
    pdftotext nichts liefern, das Modell sieht die Seiten aber.
    """
    daten = base64.standard_b64encode(Path(pfad).read_bytes()).decode("ascii")
    return {
        "type": "document",
        "source": {"type": "base64", "media_type": "application/pdf", "data": daten},
    }


def text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}
