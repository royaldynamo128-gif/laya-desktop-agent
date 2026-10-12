"""Installed-application index built from .desktop files.

Resolution is deterministic and offline: Laya never guesses an executable -
it resolves a spoken name ("chrome", "my notes", "file manager") to an actual
installed .desktop entry, with an alias table for common spoken forms.
The index is cached and refreshed on demand (installed apps change rarely).
"""

from __future__ import annotations

import configparser
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Iterable

from ..log import get_logger

log = get_logger("appindex")

__all__ = ["AppEntry", "AppIndex"]


@dataclass
class AppEntry:
    app_id: str          # desktop-file id, e.g. "google-chrome.desktop"
    name: str            # "Google Chrome"
    generic: str = ""    # "Web Browser"
    exec: str = ""       # "google-chrome-stable %U"
    categories: str = ""
    icon: str = ""
    desktop_file: str = ""
    terminal: bool = False

    @property
    def norm(self) -> str:
        return _norm(self.name)

    def matches(self, query: str) -> bool:
        nq = _norm(query)
        return nq in (self.norm, _norm(self.generic)) if nq else False


def _norm(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum() or ch == " ").strip()


def default_desktop_dirs() -> list[Path]:
    dirs = [
        Path("/usr/share/applications"),
        Path.home() / ".local/share/applications",
        Path("/var/lib/flatpak/exports/share/applications"),
        Path.home() / ".local/share/flatpak/exports/share/applications",
    ]
    return [d for d in dirs if d.is_dir()]


class AppIndex:
    """Cached view of installed applications (from .desktop files)."""

    def __init__(self, dirs: Iterable[Path] | None = None, aliases: dict[str, str] | None = None,
                 cache_ttl_s: float = 300.0) -> None:
        self._dirs = list(dirs) if dirs is not None else default_desktop_dirs()
        self._aliases: dict[str, str] = {k.lower(): v for k, v in (aliases or {}).items()}
        self._apps: list[AppEntry] = []
        self._loaded_at = 0.0
        self._ttl = cache_ttl_s

    # ----------------------------------------------------------------- parse
    def rescan(self, force: bool = False) -> int:
        if not force and self._apps and time.monotonic() - self._loaded_at < self._ttl:
            return len(self._apps)
        apps: list[AppEntry] = []
        seen: set[str] = set()
        for directory in self._dirs:
            try:
                files = sorted(directory.glob("*.desktop"))
            except OSError:
                continue
            for desktop_file in files:
                app_id = desktop_file.name
                if app_id in seen:
                    continue
                entry = self._parse_desktop(desktop_file)
                if entry:
                    seen.add(app_id)
                    apps.append(entry)
        self._apps = apps
        self._loaded_at = time.monotonic()
        log.debug("app index: %d entries from %d dirs", len(apps), len(self._dirs))
        return len(apps)

    @staticmethod
    def _parse_desktop(path: Path) -> AppEntry | None:
        parser = configparser.ConfigParser(
            strict=False, interpolation=None, delimiters=("=",), comment_prefixes=("#",)
        )
        try:
            parser.read(path, encoding="utf-8")
        except (OSError, configparser.Error, UnicodeDecodeError):
            return None
        if "Desktop Entry" not in parser:
            return None
        section = parser["Desktop Entry"]
        if section.getboolean("Hidden", False) or section.getboolean("NoDisplay", False):
            return None
        name = section.get("Name", "").strip()
        if not name:
            return None
        return AppEntry(
            app_id=path.name,
            name=name,
            generic=section.get("GenericName", "").strip(),
            exec=section.get("Exec", "").strip(),
            categories=section.get("Categories", "").strip(),
            icon=section.get("Icon", "").strip(),
            desktop_file=str(path),
            terminal=section.getboolean("Terminal", False),
        )

    # ---------------------------------------------------------------- search
    def search(self, query: str, limit: int = 5) -> list[tuple[int, AppEntry]]:
        """Fuzzy search for an app by spoken name. Returns (score, entry) desc."""
        self.rescan()
        nquery = _norm(query)
        if not nquery:
            return []
        scored: list[tuple[int, AppEntry]] = []
        for app in self._apps:
            candidates = {app.norm: 1.0}
            if app.generic:
                candidates[_norm(app.generic)] = 0.9
            for candidate, weight in candidates.items():
                score = 0
                if candidate == nquery:
                    score = 100
                elif candidate.startswith(nquery) or nquery.startswith(candidate):
                    score = 85
                elif nquery in candidate:
                    score = 70
                if not score:
                    ratio = SequenceMatcher(None, nquery, candidate).ratio()
                    if ratio > 0.72:
                        score = int(ratio * 60)
                if score:
                    scored.append((int(score * weight), app))
        scored.sort(key=lambda pair: (-pair[0], pair[1].name))
        # de-duplicate apps that scored via multiple fields, keep best
        best: dict[str, tuple[int, AppEntry]] = {}
        for score, app in scored:
            if app.app_id not in best:
                best[app.app_id] = (score, app)
        return sorted(best.values(), key=lambda pair: -pair[0])[:limit]

    def resolve(self, spoken: str) -> AppEntry | None:
        """Resolve a spoken name to an app via alias table then fuzzy search."""
        self.rescan()
        alias_target = self._aliases.get(spoken.lower().strip())
        if alias_target:
            for app in self._apps:
                if app.app_id == alias_target or app.norm == _norm(alias_target) or Path(app.desktop_file).stem == alias_target:
                    return app
            # alias may itself be a fuzzy spoken form
            hits = self.search(alias_target, limit=1)
            if hits and hits[0][0] >= 70:
                return hits[0][1]
        hits = self.search(spoken, limit=1)
        if hits and hits[0][0] >= 70:
            return hits[0][1]
        return None

    def all_apps(self) -> list[AppEntry]:
        self.rescan()
        return list(self._apps)
