"""Deterministic fast-path intent rules.

Simple, well-understood requests ("open chrome", "volume up", "scroll down",
"pause the music", "open youtube and search for lofi") are resolved by code -
no model call, no network, sub-millisecond latency. This is both a speed and a
correctness feature: the common 80% of utterances never depend on a model.

Each rule receives the normalised utterance and returns a list of validated
ActionSpecs, or None if it does not match. The first matching rule wins.
"""

from __future__ import annotations

import re
from urllib.parse import quote_plus

from ..decide.schema import ActionType, validate_action
from .appindex import AppIndex

__all__ = ["FastPath", "SEARCH_SITES"]

WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}

SEARCH_SITES: dict[str, str] = {
    "google": "https://www.google.com/search?q={q}",
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={q}",
    "github": "https://github.com/search?q={q}",
    "amazon": "https://www.amazon.com/s?k={q}",
    "stack overflow": "https://stackoverflow.com/search?q={q}",
    "stackoverflow": "https://stackoverflow.com/search?q={q}",
    "reddit": "https://www.reddit.com/search/?q={q}",
    "duckduckgo": "https://duckduckgo.com/?q={q}",
    "bing": "https://www.bing.com/search?q={q}",
    "maps": "https://www.google.com/maps/search/{q}",
    "twitter": "https://twitter.com/search?q={q}",
    "x dot com": "https://x.com/search?q={q}",
}

_SITE_PATTERN = "|".join(re.escape(s.replace(" ", r"\s+")) for s in SEARCH_SITES)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower().strip())


class FastPath:
    """Ordered deterministic rules -> validated actions."""

    def __init__(self, appindex: AppIndex) -> None:
        self.apps = appindex

    def match(self, utterance: str) -> list | None:
        u = _norm(utterance)
        u = re.sub(r"^(hey |ok |okay )?laya[, ]*", "", u)  # tolerate wake prefix
        for rule in (
            self._rule_compound_launch,
            self._rule_open_app,
            self._rule_site_search,
            self._rule_open_url,
            self._rule_volume,
            self._rule_media,
            self._rule_brightness,
            self._rule_scroll,
            self._rule_window,
            self._rule_type,
            self._rule_press_keys,
            self._rule_screenshot,
        ):
            actions = rule(u)
            if actions:
                return actions
        return None

    # ------------------------------------------------------------------ rules
    def _rule_open_app(self, u: str):
        m = re.match(
            r"^(?:please\s+)?(?:open|launch|start|run|show me)\s+(?:the\s+|my\s+)?(.+?)\s*(?:app|application)?\s*$",
            u,
        )
        if not m:
            return None
        spoken = m.group(1).strip()
        # Compound commands ("open kate and type X", "open chrome then find Y")
        # are NOT simple launches - let the decision engine plan them properly.
        if re.search(r"\b(and|then|after that|also|afterwards)\b", spoken):
            return None
        # "downloads folder" / "home folder" open the file manager at a location
        folder = re.match(r"^(downloads|documents|desktop|pictures|music|videos|home)\s+folder$", spoken)
        if folder:
            where = folder.group(1)
            target = "file manager" if where != "home" else "dolphin"
            app = self.apps.resolve(target)
            if app is None:
                return None
            path_arg = "file://" + str(__import__("pathlib").Path.home() / ("" if where == "home" else where.capitalize()))
            action = validate_action(
                "LAUNCH_APP",
                {"app": app.name, "args": [path_arg]},
                expect=f"file manager opens at {where}",
            )
            return [action]
        app = self.apps.resolve(spoken)
        if app is None:
            return None
        return [
            validate_action(
                "LAUNCH_APP",
                {"app": app.name},
                expect=f"{app.name} window appears",
            )
        ]

    def _rule_site_search(self, u: str):
        m = re.match(
            rf"^(?:open\s+)?({_SITE_PATTERN})(?:\.com)?\s+and\s+(?:search|look)\s+(?:for\s+|up\s+)?(.+?)\s*$",
            u,
        )
        if m:
            site, query = m.group(1), m.group(2)
            template = SEARCH_SITES.get(site) or SEARCH_SITES.get(re.sub(r"\s+", " ", site))
            if template:
                url = template.format(q=quote_plus(query))
                return [
                    validate_action("OPEN_URL", {"url": url}, expect=f"search results for {query!r} are shown")
                ]
        m = re.match(rf"^(?:search|look up)\s+(.+?)\s+on\s+({_SITE_PATTERN})\s*$", u)
        if m:
            query, site = m.group(1), m.group(2)
            template = SEARCH_SITES.get(site)
            if template:
                url = template.format(q=quote_plus(query))
                return [
                    validate_action("OPEN_URL", {"url": url}, expect=f"search results for {query!r} are shown")
                ]
        m = re.match(r"^play\s+(.+?)\s+on\s+youtube\s*$", u)
        if m:
            url = SEARCH_SITES["youtube"].format(q=quote_plus(m.group(1)))
            return [validate_action("OPEN_URL", {"url": url}, expect="youtube results are shown")]
        return None

    def _rule_open_url(self, u: str):
        m = re.match(r"^(?:open|go to|visit)\s+((?:https?://)?[a-z0-9][a-z0-9\-]*(?:\.[a-z0-9\-]+)+\S*)\s*$", u)
        if not m:
            return None
        url = m.group(1)
        return [validate_action("OPEN_URL", {"url": url}, expect="the page opens in the browser")]

    def _rule_volume(self, u: str):
        m = re.match(r"^(?:set\s+)?volume\s+to\s+(\d{1,3})(?:\s+(?:percent|%))?\s*$", u)
        if m:
            return [validate_action("SET_VOLUME", {"op": "set", "level": int(m.group(1))}, expect="volume level matches")]
        m = re.match(r"^(?:turn\s+)?(?:the\s+)?volume\s+(up|down)\s*(?:(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+times)?\s*$", u)
        if m:
            count = WORD_NUMBERS.get(m.group(2) or "", 1) if m.group(2) else 1
            actions = [
                validate_action("SET_VOLUME", {"op": m.group(1), "step": 10}, expect="volume changes audibly")
                for _ in range(min(count, 5))
            ]
            return actions
        if re.match(r"^(mute|unmute)(\s+the\s+(volume|sound|audio))?\s*$", u):
            return [validate_action("SET_VOLUME", {"op": "mute" if u.startswith("mute") else "unmute"}, expect="mute state toggles")]
        return None

    def _rule_media(self, u: str):
        mapping = [
            (r"^(?:pause|resume)(?:\s+(?:the\s+)?(music|media|playback|video))?$", "play_pause"),
            (r"^play(?:\s+(?:the\s+)?(music|media|song))?$", "play"),
            (r"^next\s+(?:track|song|video|media)$", "next"),
            (r"^(?:previous|last)\s+(?:track|song|video|media)$", "previous"),
        ]
        for pattern, op in mapping:
            if re.match(pattern, u):
                return [validate_action("MEDIA", {"op": op}, expect="playback state changes")]
        return None

    def _rule_brightness(self, u: str):
        m = re.match(r"^(?:set\s+)?brightness\s+to\s+(\d{1,3})(?:\s+percent)?\s*$", u)
        if m:
            return [validate_action("BRIGHTNESS", {"op": "set", "level": int(m.group(1))}, expect="brightness changes")]
        m = re.match(r"^(?:turn\s+)?(?:the\s+)?brightness\s+(up|down)\s*$", u)
        if m:
            return [validate_action("BRIGHTNESS", {"op": m.group(1), "step": 15}, expect="brightness changes")]
        return None

    def _rule_scroll(self, u: str):
        m = re.match(r"^scroll\s+(up|down|left|right)(?:\s+(a\s+bit|a\s+little|slowly|slightly))?(?:\s+(\d+|one|two|three|four|five)\s+times)?\s*$", u)
        if not m:
            return None
        direction = m.group(1)
        amount = "small" if m.group(2) else "medium"
        count = WORD_NUMBERS.get(m.group(3) or "", 1) if m.group(3) else 1
        return [
            validate_action("SCROLL", {"direction": direction, "amount": amount, "count": min(count, 10)},
                            expect="content scrolls")
        ]

    def _rule_window(self, u: str):
        if re.match(r"^(?:switch|change)\s+(?:to\s+)?(?:the\s+)?next\s+window$", u):
            return [validate_action("SWITCH_WINDOW", {"direction": "next"}, expect="another window is focused")]
        if re.match(r"^(?:switch|change)\s+to\s+(?:the\s+)?previous\s+window$", u):
            return [validate_action("SWITCH_WINDOW", {"direction": "previous"}, expect="previous window is focused")]
        if re.match(r"^(?:switch|change|alt)\s+(?:the\s+)?window$", u):
            return [validate_action("SWITCH_WINDOW", {"direction": "next"}, expect="another window is focused")]
        m = re.match(r"^(?:switch|change)\s+(?:to|over\s+to)\s+(.+)$", u)
        if m:
            target = m.group(1).strip()
            app = self.apps.resolve(target)
            arg = {"app": app.name} if app else {"window": target}
            return [validate_action("FOCUS_WINDOW", arg, expect=f"{target} window is focused")]
        if re.match(r"^next\s+tab$", u):
            return [validate_action("SWITCH_TAB", {"direction": "next"}, expect="next tab is shown")]
        if re.match(r"^(?:previous|last)\s+tab$", u):
            return [validate_action("SWITCH_TAB", {"direction": "previous"}, expect="previous tab is shown")]
        if re.match(r"^close\s+(?:this\s+)?(?:tab|window)$", u):
            from ..decide.schema import ActionType  # local import to keep header clean
            if u.startswith("close tab") or u == "close this tab":
                return [validate_action("PRESS_KEYS", {"keys": ["ctrl+w"]}, expect="tab closes")]
            return [validate_action("CLOSE_WINDOW", {}, expect="window closes")]
        if re.match(r"^(?:minimi[sz]e|maximi[sz]e|restore)\b", u):
            state = "minimize" if u.startswith("minimi") else ("maximize" if u.startswith("maximi") else "restore")
            return [validate_action("WINDOW_STATE", {"state": state}, expect=f"window {state}d")]
        return None

    def _rule_screenshot(self, u: str):
        if re.match(r"^(?:take|capture)\s+(?:a\s+)?screenshot$", u):
            return [validate_action("SCREENSHOT", {"save": True}, expect="screenshot file saved")]
        return None

    def _rule_compound_launch(self, u: str):
        m = re.match(r"^(?:please\s+)?(?:open|launch)\s+(.+?)\s+(?:and\s+then|then|and\s+also)\s+(?:open|launch)\s+(.+?)$", u)
        if m:
            app1_name, app2_name = m.group(1).strip(), m.group(2).strip()
            app1 = self.apps.resolve(app1_name)
            app2 = self.apps.resolve(app2_name)
            if app1 and app2:
                return [
                    validate_action("LAUNCH_APP", {"app": app1.name}, expect=f"{app1.name} window appears"),
                    validate_action("LAUNCH_APP", {"app": app2.name}, expect=f"{app2.name} window appears"),
                ]
        return None

    def _rule_type(self, u: str):
        m = re.match(r"^(?:please\s+)?type\s+(.+)$", u)
        if m:
            text = m.group(1).strip()
            return [validate_action("TYPE_TEXT", {"text": text, "append_newline": False}, expect=f"typed text '{text}' into focused field")]
        return None

    def _rule_press_keys(self, u: str):
        m = re.match(r"^(?:please\s+)?press\s+([a-z0-9\+\s\-_]+)$", u)
        if m:
            raw = m.group(1).strip()
            key = raw.replace("control", "ctrl").replace(" ", "")
            return [validate_action("PRESS_KEYS", {"keys": [key]}, expect=f"pressed {key}")]
        return None

