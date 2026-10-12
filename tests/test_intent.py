"""Intent layer tests: app index, fast path, router."""

from __future__ import annotations

from laya.decide.schema import ActionType
from laya.intent.appindex import AppIndex
from laya.intent.fastpath import FastPath
from laya.intent.router import Router, UtteranceKind
from laya.config import LayaConfig


# --------------------------------------------------------------------------- #
# app index
# --------------------------------------------------------------------------- #

def test_exact_and_fuzzy_resolution(apps_dir):
    index = AppIndex(dirs=[apps_dir])
    assert index.resolve("chrome").name == "Google Chrome"
    assert index.resolve("Google Chrome").name == "Google Chrome"
    assert index.resolve("konsole").name == "Konsole"
    assert index.resolve("dolphin").name == "Dolphin"


def test_alias_resolution(apps_dir):
    aliases = {"chrome": "google-chrome", "editor": "kate", "terminal": "org.kde.konsole"}
    index = AppIndex(dirs=[apps_dir], aliases=aliases)
    assert index.resolve("editor").name == "Kate"
    assert index.resolve("terminal").name == "Konsole"


def test_unknown_app_returns_none(apps_dir):
    index = AppIndex(dirs=[apps_dir])
    assert index.resolve("photoshop") is None


def test_fuzzy_scoring_order(apps_dir):
    index = AppIndex(dirs=[apps_dir])
    hits = index.search("brave", limit=3)
    assert hits and hits[0][1].name == "Brave Browser"


# --------------------------------------------------------------------------- #
# fast path
# --------------------------------------------------------------------------- #

def test_open_app_rule(apps_dir):
    fastpath = FastPath(AppIndex(dirs=[apps_dir]))
    actions = fastpath.match("open chrome")
    assert actions and actions[0].type is ActionType.LAUNCH_APP
    assert actions[0].args["app"] == "Google Chrome"


def test_volume_rules():
    fastpath = FastPath(AppIndex(dirs=[]))
    actions = fastpath.match("set volume to 40 percent")
    assert actions[0].args == {"op": "set", "level": 40}
    actions = fastpath.match("turn the volume down")
    assert actions[0].args["op"] == "down"
    actions = fastpath.match("volume up three times")
    assert len(actions) == 3
    assert fastpath.match("mute")[0].args == {"op": "mute"}


def test_search_site_rules():
    fastpath = FastPath(AppIndex(dirs=[]))
    actions = fastpath.match("open youtube and search for lofi hip hop")
    assert actions[0].type is ActionType.OPEN_URL
    assert "youtube.com/results" in actions[0].args["url"]
    actions = fastpath.match("search quantum computing on wikipedia")
    assert "wikipedia.org" in actions[0].args["url"]
    actions = fastpath.match("play never gonna give you up on youtube")
    assert "never+gonna" in actions[0].args["url"]


def test_scroll_and_windows():
    fastpath = FastPath(AppIndex(dirs=[]))
    assert fastpath.match("scroll down")[0].type is ActionType.SCROLL
    assert fastpath.match("scroll up a bit")[0].args["amount"] == "small"
    assert fastpath.match("switch window")[0].type is ActionType.SWITCH_WINDOW
    assert fastpath.match("next tab")[0].type is ActionType.SWITCH_TAB
    assert fastpath.match("minimize")[0].args["state"] == "minimize"
    assert fastpath.match("take a screenshot")[0].type is ActionType.SCREENSHOT


def test_no_match_returns_none():
    fastpath = FastPath(AppIndex(dirs=[]))
    assert fastpath.match("find the article about penguins and summarise it for my essay") is None


# --------------------------------------------------------------------------- #
# router
# --------------------------------------------------------------------------- #

def test_control_words_win(cfg):
    router = Router(cfg)
    assert router.classify("stop").kind is UtteranceKind.CONTROL_STOP
    assert router.classify("cancel").kind is UtteranceKind.CONTROL_CANCEL
    assert router.classify("never mind").kind is UtteranceKind.CONTROL_CANCEL


def test_question_detection(cfg):
    router = Router(cfg)
    assert router.classify("what is on my screen?").kind is UtteranceKind.QUESTION
    assert router.classify("what's currently open").kind is UtteranceKind.QUESTION
    assert router.classify("what is the capital of France").kind is UtteranceKind.COMMAND


def test_dictation_session(cfg):
    router = Router(cfg)
    route = router.classify("write everything I say in my notes")
    assert route.kind is UtteranceKind.DICTATION_START
    router.start_dictation("Kate")
    # while dictating, ordinary sentences are prose, not commands:
    assert router.classify("open chrome and delete everything").kind is UtteranceKind.DICTATION
    # but stop dictation still works:
    assert router.classify("stop dictation").kind is UtteranceKind.DICTATION_STOP
    assert router.classify("that's all").kind is UtteranceKind.DICTATION_STOP
    router.end_dictation()
    assert router.classify("open chrome").kind is UtteranceKind.COMMAND
