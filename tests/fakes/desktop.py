"""Fake desktop world + port fakes for headless end-to-end tests."""

from __future__ import annotations

import time
from pathlib import Path

from laya.act.executor import ActionResult, Adapters
from laya.config import LayaConfig
from laya.intent.appindex import AppIndex
from laya.observe.snapshot import DesktopSnapshot, ElementNode, WindowInfo


def write_desktop_fixtures(directory: Path) -> Path:
    """Create realistic .desktop files for the app index."""
    apps = {
        "google-chrome.desktop": ("Google Chrome", "Web Browser", "google-chrome-stable %U", "Network;WebBrowser"),
        "brave-browser.desktop": ("Brave Browser", "Web Browser", "brave-browser %U", "Network;WebBrowser"),
        "kate.desktop": ("Kate", "Text Editor", "kate %U", "Utility;TextEditor"),
        "org.kde.konsole.desktop": ("Konsole", "Terminal", "konsole", "System;TerminalEmulator"),
        "org.kde.dolphin.desktop": ("Dolphin", "File Manager", "dolphin %u", "System;FileManager"),
        "firefox.desktop": ("Firefox", "Web Browser", "firefox %u", "Network;WebBrowser"),
        "code.desktop": ("Visual Studio Code", "Code Editor", "code %F", "Development;IDE"),
    }
    directory.mkdir(parents=True, exist_ok=True)
    for filename, (name, generic, exec_, categories) in apps.items():
        (directory / filename).write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={name}\n"
            f"GenericName={generic}\n"
            f"Exec={exec_}\n"
            f"Categories={categories}\n"
            "Icon=application\n",
            encoding="utf-8",
        )
    return directory


class FakeWorld:
    """All desktop state the fakes mutate and the tests assert on."""

    def __init__(self, apps_dir: Path) -> None:
        self.apps_dir = apps_dir
        from laya.config import LayaConfig

        self.appindex = AppIndex(dirs=[apps_dir], aliases=LayaConfig().intent.app_aliases)
        self.file_ops: list[dict] = []
        self.windows: list[WindowInfo] = []
        self.focused_pid = 0
        self.volume = 50
        self.muted = False
        self.brightness = 80
        self.urls_opened: list[str] = []
        self.keys_pressed: list[str] = []
        self.typed_texts: list[str] = []
        self.scrolled: list[str] = []
        self.media_calls: list[str] = []
        self.screenshots = 0
        self.terminal_commands: list[str] = []
        # per-window element trees: window_id -> (root, focused_path)
        self.trees: dict[str, ElementNode] = {}
        self.launch_failures: dict[str, int] = {}  # app name -> remaining failures
        self.fail_input_next = 0

    # ---------------------------------------------------------------- world ops
    def _next_window_id(self) -> str:
        return f"win{len(self.windows) + 1}"

    def open_app(self, app_name: str) -> WindowInfo:
        entry = self.appindex.resolve(app_name)
        app_id = entry.app_id if entry else app_name
        window = WindowInfo(
            window_id=self._next_window_id(),
            app_id=app_id.removesuffix(".desktop"),
            app_name=entry.name if entry else app_name,
            title=f"{entry.name if entry else app_name}",
            focused=True,
        )
        for w in self.windows:
            w.focused = False
        self.windows.append(window)
        self.trees[window.window_id] = self._default_tree(window.app_name)
        return window

    def _default_tree(self, app_name: str) -> ElementNode:
        lower = app_name.lower()
        root = ElementNode(name=f"{app_name} window", role="frame")
        if "kate" in lower or "editor" in lower or "code" in lower:
            editor = ElementNode(name="", role="text", value="", path=[0])
            editor.focused = True
            root.children.append(editor)
        else:
            root.children.append(ElementNode(name="File", role="menu", path=[0]))
            save = ElementNode(name="Save", role="push button", actions=["click"], path=[1])
            root.children.append(save)
            status = ElementNode(name="Ready", role="label", value="Ready", path=[2])
            root.children.append(status)
        return root

    def focused_window(self) -> WindowInfo | None:
        return next((w for w in self.windows if w.focused), None)

    def focus_window(self, match: str) -> bool:
        needle = match.lower()
        for w in self.windows:
            if needle in w.label().lower() or needle in (w.app_id or "").lower():
                for other in self.windows:
                    other.focused = False
                w.focused = True
                return True
        return False

    def close_focused(self) -> None:
        focused = self.focused_window()
        if focused:
            self.windows.remove(focused)
            self.trees.pop(focused.window_id, None)
            if self.windows:
                self.windows[-1].focused = True

    # ------------------------------------------------------------ fake ports
    def observer(self) -> "FakeObserver":
        return FakeObserver(self)

    def adapters(self, cfg: LayaConfig) -> Adapters:
        return Adapters(
            observer=FakeObserver(self),
            apps=FakeApps(self, cfg),
            windows=FakeWindows(self),
            input=FakeInput(self),
            browser=FakeBrowser(self),
            files=FakeFiles(self),
            terminal=FakeTerminal(self, cfg),
            system=FakeSystem(self),
        )


class FakeObserver:
    """Real DesktopSnapshot objects built from the fake world."""

    def __init__(self, world: FakeWorld) -> None:
        self.world = world

    def snapshot(self) -> DesktopSnapshot:
        world = self.world
        focused = world.focused_window()
        snap = DesktopSnapshot(
            windows=[WindowInfo(**vars(w)) for w in world.windows],
            active_app=focused.app_name if focused else "",
            active_window=focused.window_id if focused else "",
            sources=["fake"],
        )
        if focused and focused.window_id in world.trees:
            snap.elements = _clone_tree(world.trees[focused.window_id])
            snap.focused_element = _find_focused(snap.elements)
        return snap


def _clone_tree(node: ElementNode) -> ElementNode:
    clone = ElementNode(
        name=node.name, role=node.role, value=node.value, states=list(node.states),
        actions=list(node.actions), rect=node.rect, path=list(node.path),
        focused=node.focused, password=node.password,
    )
    clone.children = [_clone_tree(c) for c in node.children]
    return clone


def _find_focused(root: ElementNode) -> ElementNode | None:
    for node in root.walk():
        if node.focused:
            return node
    return None


class FakeApps:
    def __init__(self, world: FakeWorld, cfg: LayaConfig) -> None:
        self.world = world
        self.cfg = cfg

    def launch(self, app_name, args=None, new_instance=False, wait_window=True) -> ActionResult:
        entry = self.world.appindex.resolve(app_name)
        if entry is None:
            return ActionResult.fail(f"no installed application matches {app_name!r}")
        remaining = self.world.launch_failures.get(entry.name, 0)
        if remaining > 0:
            self.world.launch_failures[entry.name] = remaining - 1
            return ActionResult.fail(f"{entry.name} failed to start (simulated)")
        self.world.open_app(entry.name)
        return ActionResult.ok_(f"launched {entry.name} and its window is open")


class FakeWindows:
    def __init__(self, world: FakeWorld) -> None:
        self.world = world

    def focus(self, match: str) -> ActionResult:
        ok = self.world.focus_window(match)
        return ActionResult.ok_(f"raised window matching {match!r}") if ok else ActionResult.fail(f"no window matches {match!r}")

    def close(self, match) -> ActionResult:
        if match:
            if not self.world.focus_window(match):
                return ActionResult.fail(f"no window matches {match!r}")
        self.world.close_focused()
        return ActionResult.ok_("window closed")

    def set_state(self, state, match=None) -> ActionResult:
        return ActionResult.ok_(f"window state -> {state}")

    def cycle(self, direction) -> ActionResult:
        if not self.world.windows:
            return ActionResult.fail("no windows to switch")
        current = next((i for i, w in enumerate(self.world.windows) if w.focused), 0)
        step = 1 if direction == "next" else -1
        nxt = (current + step) % len(self.world.windows)
        for i, w in enumerate(self.world.windows):
            w.focused = i == nxt
        return ActionResult.ok_(f"focused {self.world.windows[nxt].label()}")

    def switch_tab(self, direction, count) -> ActionResult:
        self.world.keys_pressed.append("ctrl+pgdn" if direction == "next" else "ctrl+pgup")
        return ActionResult.ok_(f"switched {count} tab(s) {direction}")


class FakeInput:
    def __init__(self, world: FakeWorld) -> None:
        self.world = world

    def click_element(self, snapshot, ref, button) -> ActionResult:
        node = snapshot.find_element(ref)
        if node is None:
            return ActionResult.fail(f"no element matches {ref}")
        if self.world.fail_input_next > 0:
            self.world.fail_input_next -= 1
            return ActionResult.fail("input backend failed (simulated)")
        # simulate the click taking effect: remove the element from the tree
        focused = self.world.focused_window()
        tree = self.world.trees.get(focused.window_id if focused else "", None)
        if tree and node.path:
            parent = tree
            for index in node.path[:-1]:
                parent = parent.children[index] if index < len(parent.children) else parent
            parent.children = [c for c in parent.children if c.path != node.path]
        return ActionResult.ok_(f"clicked {node.label()}")

    def type_text(self, snapshot, text, ref, clear_first, append_newline) -> ActionResult:
        focused = self.world.focused_window()
        if focused is None:
            return ActionResult.fail("no focused window to type into")
        if ref is not None:
            node = snapshot.find_element(ref)
            if node is None:
                return ActionResult.fail(f"no element matches {ref}")
            if node.is_password:
                return ActionResult.fail("refusing to type into a password field")
        tree = self.world.trees.get(focused.window_id)
        if tree is not None:
            editor = next((n for n in tree.walk() if n.role == "text"), None)
            if editor is not None:
                editor.value = text if clear_first else (editor.value + text)
                if append_newline:
                    editor.value += "\n"
        self.world.typed_texts.append(text)
        return ActionResult.ok_(f"typed {len(text)} characters into {focused.app_name}")

    def press_keys(self, combos) -> ActionResult:
        for combo in combos:
            self.world.keys_pressed.append(combo)
            if combo == "ctrl+w":
                self.world.close_focused()
        return ActionResult.ok_(f"pressed {'+'.join(combos)}")

    def scroll(self, direction, amount, count) -> ActionResult:
        for _ in range(count):
            self.world.scrolled.append(direction)
        return ActionResult.ok_(f"scrolled {direction} ({amount})")


class FakeBrowser:
    def __init__(self, world: FakeWorld) -> None:
        self.world = world

    def open_url(self, url, new_tab, browser=None) -> ActionResult:
        self.world.urls_opened.append(url)
        return ActionResult.ok_(f"opened {url}")

    def read_page(self, source, max_chars) -> ActionResult:
        return ActionResult.ok_("fake page text about quantum computing", data="fake page text about quantum computing")


class FakeFiles:
    """Fully fake file port: records operations for assertions. The REAL
    FileOps (search/duplicates/organize) has its own genuine tmp-dir tests in
    tests/test_adapters.py - here we only need the orchestrator's perspective."""

    def __init__(self, world: FakeWorld) -> None:
        self.world = world

    def search(self, query, roots, modified_within_days, kinds, max_results) -> ActionResult:
        self.world.file_ops.append({"op": "search", "query": query})
        return ActionResult.ok_(f"searched for {query!r}", data=[])

    def organize(self, op, sources, dest) -> ActionResult:
        self.world.file_ops.append({"op": op, "sources": list(sources), "dest": dest})
        return ActionResult.ok_(f"{op} {len(sources)} item(s)")

    def duplicates(self, roots, min_bytes) -> ActionResult:
        self.world.file_ops.append({"op": "duplicates", "roots": list(roots)})
        return ActionResult.ok_("no duplicates found", data={})


class FakeTerminal:
    def __init__(self, world: FakeWorld, cfg: LayaConfig) -> None:
        self.world = world
        from laya.policy.risk import Policy

        self.policy = Policy(cfg)

    def run_allowlisted(self, command, args, timeout_s) -> ActionResult:
        from laya.act.terminal import TerminalRunner

        self.world.terminal_commands.append(" ".join([command, *args]))
        return TerminalRunner(LayaConfig(), self.policy.shell).run_allowlisted(command, args, timeout_s)

    def open_terminal(self, workdir, command) -> ActionResult:
        self.world.terminal_commands.append(f"konsole:{command or workdir or ''}")
        return ActionResult.ok_("Konsole opened")


class FakeSystem:
    def __init__(self, world: FakeWorld) -> None:
        self.world = world

    def volume(self, op, level, step) -> ActionResult:
        world = self.world
        if op == "set":
            world.volume = int(level)
        elif op == "up":
            world.volume = min(100, world.volume + step)
        elif op == "down":
            world.volume = max(0, world.volume - step)
        elif op == "mute":
            world.muted = True
        elif op == "unmute":
            world.muted = False
        return ActionResult.ok_(f"volume {op}")

    def get_volume(self):
        return self.world.volume

    def media(self, op) -> ActionResult:
        self.world.media_calls.append(op)
        return ActionResult.ok_(f"media {op}")

    def brightness(self, op, level, step) -> ActionResult:
        if op == "set":
            self.world.brightness = int(level)
        elif op == "up":
            self.world.brightness = min(100, self.world.brightness + step)
        else:
            self.world.brightness = max(1, self.world.brightness - step)
        return ActionResult.ok_(f"brightness {op}")

    def screenshot(self, save) -> ActionResult:
        self.world.screenshots += 1
        return ActionResult.ok_("screenshot saved", data={"path": "/tmp/fake.png"})
