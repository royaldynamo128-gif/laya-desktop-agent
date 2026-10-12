"""Compact, redacted context builder for decision requests.

Sends only what the next decision needs: active window, a capped element
tree, recent step results - bounded by max_context_elements/chars. Cheap,
cacheable data (like the installed app list) is summarized, not dumped.
"""

from __future__ import annotations

from ..config import LayaConfig
from ..decide.schema import action_reference
from ..intent.appindex import AppIndex
from ..observe.snapshot import DesktopSnapshot

__all__ = ["build_context", "describe_screen", "action_reference_text"]


def action_reference_text() -> str:
    return action_reference()


def build_context(
    snapshot: DesktopSnapshot,
    cfg: LayaConfig,
    appindex: AppIndex,
    extra_notes: list[str] | None = None,
) -> str:
    parts: list[str] = []
    focused = snapshot.focused_window
    parts.append(
        f"ACTIVE: {focused.label() if focused else '(unknown)'}"
    )
    parts.append("")
    parts.append(snapshot.summary(
        max_elements=cfg.decide.max_context_elements,
        max_chars=cfg.decide.max_context_chars,
    ))
    # A short app list helps the model pick LAUNCH_APP targets without
    # guessing names; it is cached and cheap.
    apps = ", ".join(app.name for app in appindex.all_apps()[:40])
    if apps:
        parts.append("")
        parts.append(f"INSTALLED APPS (excerpt): {apps}")
    if extra_notes:
        parts.append("")
        parts.extend("NOTE: " + note for note in extra_notes)
    text = "\n".join(parts)
    limit = cfg.decide.max_context_chars
    return text if len(text) <= limit else text[: limit - 20] + "\n(truncated)"


def describe_screen(snapshot: DesktopSnapshot) -> str:
    """Deterministic screen description for the QUESTION route (no model)."""
    return snapshot.describe_for_user()
