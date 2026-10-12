"""Desktop snapshot models.

A DesktopSnapshot is the structured, redacted representation of the desktop
that flows into the decision engine. It is built by the observers
(AT-SPI first, then KWin window info, then OCR text as a fallback) and
consumed by: the context builder (model prompt), the executor (element
lookup), the verifiers (before/after diffs), and the question handler
("what is on my screen?").

Privacy: password/secret field values are masked at construction time and
never leave the observer layer.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

__all__ = ["ElementNode", "WindowInfo", "DesktopSnapshot", "PASSWORD_ROLES"]

PASSWORD_ROLES = {"password", "password text", "secret", "pin"}
_REDACTED = "«redacted»"


@dataclass
class ElementNode:
    name: str = ""
    role: str = ""
    value: str = ""          # masked for password fields
    states: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)  # AT-SPI actions: click, press, ...
    rect: tuple[int, int, int, int] | None = None      # x, y, w, h (for pointer fallback)
    path: list[int] = field(default_factory=list)      # child indices from the app root
    children: list["ElementNode"] = field(default_factory=list)
    focused: bool = False
    password: bool = False

    @property
    def is_password(self) -> bool:
        return self.password or self.role.lower() in PASSWORD_ROLES

    def label(self) -> str:
        name = self.name or "(unnamed)"
        return f"{name} [{self.role}]" + (" (focused)" if self.focused else "")

    def find(self, name=None, role=None, text_contains=None, ordinal=1) -> "ElementNode | None":
        """Depth-first search matching an element reference. ordinal is 1-based."""
        matches = 0
        for node in self.walk():
            if name is not None and name.lower() not in node.name.lower():
                continue
            if role is not None and role.lower() not in node.role.lower():
                continue
            if text_contains is not None and text_contains.lower() not in (node.name + " " + node.value).lower():
                continue
            matches += 1
            if matches == ordinal:
                return node
        return None

    def walk(self):
        stack = [self]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(node.children))

    def count(self) -> int:
        total = 0
        for _ in self.walk():
            total += 1
        return total


@dataclass
class WindowInfo:
    window_id: str = ""
    app_id: str = ""          # e.g. "google-chrome", "kate"
    app_name: str = ""        # human name
    title: str = ""
    focused: bool = False
    pid: int | None = None

    def label(self) -> str:
        return f"{self.app_name or self.app_id}: {self.title or '(no title)'}" + (" [focused]" if self.focused else "")


@dataclass
class DesktopSnapshot:
    windows: list[WindowInfo] = field(default_factory=list)
    active_app: str = ""             # app_name of the focused window
    active_window: str = ""
    focused_element: ElementNode | None = None
    elements: ElementNode | None = None   # root of the active app's tree (may be None)
    screen_text: str = ""                 # OCR fallback text
    sources: list[str] = field(default_factory=list)  # which observers contributed
    ts: float = field(default_factory=time.monotonic)

    # ------------------------------------------------------------- utilities
    @property
    def focused_window(self) -> WindowInfo | None:
        for window in self.windows:
            if window.focused:
                return window
        return None

    def age_ms(self) -> float:
        return (time.monotonic() - self.ts) * 1000.0

    def stale(self, stale_after_ms: float) -> bool:
        return self.age_ms() > stale_after_ms

    def find_element(self, ref: dict) -> ElementNode | None:
        """Resolve an element reference {name, role, ordinal, text_contains, path}."""
        if not self.elements:
            return None
        if ref.get("path"):
            node = self.elements
            for index in ref["path"]:
                if index < len(node.children):
                    node = node.children[index]
                else:
                    return None
            return node
        return self.elements.find(
            name=ref.get("name"),
            role=ref.get("role"),
            text_contains=ref.get("text_contains"),
            ordinal=ref.get("ordinal", 1),
        )

    def summary(self, max_elements: int = 60, max_chars: int = 3000) -> str:
        """Compact human/model-readable rendering of the desktop state."""
        lines: list[str] = []
        if self.windows:
            lines.append("WINDOWS:")
            for window in self.windows[:12]:
                lines.append(f"  - {window.label()}")
        else:
            lines.append("WINDOWS: (none visible / observer unavailable)")
        if self.elements:
            lines.append(f"FOCUSED APP ELEMENTS ({self.active_app or 'unknown'}):")
            shown = 0
            stack: list[tuple[ElementNode, int]] = [(self.elements, 0)]
            while stack and shown < max_elements and len("\n".join(lines)) < max_chars:
                node, depth = stack.pop()
                shown += 1
                value = node.value if not node.is_password else _REDACTED
                detail = f" = {value[:80]}" if value else ""
                actions = f" actions={','.join(node.actions[:4])}" if node.actions else ""
                lines.append("  " + "  " * depth + "- " + node.label() + detail + actions)
                stack.extend(reversed([(child, depth + 1) for child in node.children]))
        if self.screen_text and not self.elements:
            lines.append("SCREEN TEXT (OCR fallback):")
            lines.append("  " + self.screen_text[:600].replace("\n", " | "))
        if not lines:
            lines.append("(no observation available)")
        return "\n".join(lines)

    def describe_for_user(self) -> str:
        """Plain-language answer for 'what is on my screen?'."""
        if not self.windows:
            return "I can't see any windows right now - the desktop observer is unavailable."
        focused = self.focused_window
        parts = []
        if focused:
            parts.append(f"You're in {focused.app_name or focused.app_id}" +
                         (f", window titled {focused.title!r}" if focused.title else ""))
        others = [w.label() for w in self.windows if not w.focused and w.app_id != focused.app_id]
        if others:
            parts.append(f"Other open windows: {'; '.join(others[:5])}")
        if self.focused_element and self.focused_element.name:
            parts.append(f"The focused control is {self.focused_element.label()}")
        return ". ".join(parts) + "."
