"""/config/zvg als Git-Repository (Paragraph 12).

Selbsttaetiger Commit nach jedem Lauf und jeder Regelaenderung. Damit ist
beantwortbar, welche Fassung galt, als ein Objekt abgelehnt wurde.

Git ist eine Annehmlichkeit, keine Voraussetzung: fehlt es, meldet dieses
Modul das und die Anwendung laeuft weiter.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from konfig import Konfig

log = logging.getLogger("zvg.git")


class GitAblage:
    def __init__(self, k: Konfig, verzeichnis: str | Path | None = None) -> None:
        self.k = k
        self.pfad = Path(verzeichnis or k("ablage.konfig_dir"))
        self.aktiv = bool(k("ablage.git_aktiv", True))

    def _git(self, *befehl: str, pruefen: bool = False) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(self.pfad), *befehl],
            capture_output=True, text=True, timeout=60, check=pruefen,
        )

    @property
    def verfuegbar(self) -> bool:
        if not self.aktiv or not self.pfad.exists():
            return False
        try:
            return self._git("rev-parse", "--git-dir").returncode == 0
        except (FileNotFoundError, subprocess.SubprocessError):
            return False

    def anlegen(self) -> bool:
        """Legt das Repository an, falls es noch keines ist."""
        if not self.aktiv:
            return False
        self.pfad.mkdir(parents=True, exist_ok=True)
        try:
            if self._git("rev-parse", "--git-dir").returncode != 0:
                self._git("init", "-q")
                self._git("config", "user.name", str(self.k("ablage.git_name")))
                self._git("config", "user.email", str(self.k("ablage.git_email")))
                # Die Datenbank gehoert nicht ins Repo - sie liegt in /data.
                (self.pfad / ".gitignore").write_text(
                    "*.sqlite3\n*.sqlite3-wal\n*.sqlite3-shm\n__pycache__/\n", encoding="utf-8"
                )
                log.info("Git-Repository in %s angelegt", self.pfad)
            return True
        except (FileNotFoundError, subprocess.SubprocessError) as fehler:
            log.warning("Git nicht verfuegbar: %s", fehler)
            return False

    def sichern(self, meldung: str) -> bool:
        """Commit, falls es etwas zu sichern gibt."""
        if not self.verfuegbar:
            return False
        try:
            self._git("add", "-A")
            if not self._git("status", "--porcelain").stdout.strip():
                return False
            ergebnis = self._git("commit", "-q", "-m", meldung)
            if ergebnis.returncode != 0:
                log.warning("Commit gescheitert: %s", ergebnis.stderr.strip()[:200])
                return False
            return True
        except (FileNotFoundError, subprocess.SubprocessError) as fehler:
            log.warning("Commit gescheitert: %s", fehler)
            return False

    def verlauf(self, anzahl: int = 20) -> list[dict[str, str]]:
        """Die letzten Commits - fuer die Ansicht 'Regeln und Entscheidungen'."""
        if not self.verfuegbar:
            return []
        ergebnis = self._git("log", f"-{anzahl}", "--pretty=format:%h%x1f%aI%x1f%s")
        eintraege = []
        for zeile in ergebnis.stdout.splitlines():
            teile = zeile.split("\x1f")
            if len(teile) == 3:
                eintraege.append({"kennung": teile[0], "datum": teile[1], "meldung": teile[2]})
        return eintraege
