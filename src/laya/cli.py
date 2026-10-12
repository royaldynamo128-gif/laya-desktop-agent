"""The `laya` command line interface.

  laya daemon [--foreground]       run the background agent
  laya say "open chrome" [--dry]   one-shot command (text fallback; --dry
                                   prints the structured plan without acting)
  laya repl                        interactive text session (same engine)
  laya status | stop               control a running daemon
  laya trigger press|release|toggle|cancel   hotkey events (bind in KDE!)
  laya confirm yes|no              answer a pending confirmation
  laya doctor                      capability matrix - what really works here
  laya inventory [--json]          read-only hardware/software inventory,
                                   diffed against the recorded specs
  laya benchmark [--json]          measure real latencies (fast path, pipeline)
  laya install --autostart | --kwin-script   explicit, reversible opt-ins
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import __version__
from .config import LayaConfig, load_config
from .log import get_logger, setup_logging
from .service.control import ControlServer

log = get_logger("cli")


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _connect_or_fail(cfg: LayaConfig):
    try:
        return ControlServer.call(cfg.control_socket_path, {"cmd": "status"}, timeout_s=5)
    except (ConnectionError, OSError):
        return None


# --------------------------------------------------------------------------- #
# one-shot text command (works with or without the daemon)
# --------------------------------------------------------------------------- #


def _run_local(cfg: LayaConfig, text: str, dry: bool) -> dict:
    """Run one utterance through the full local engine (no daemon needed)."""
    from .act.bundle import build_real_stack
    from .decide.provider import MockDecisionProvider, ProviderError
    from .intent.fastpath import FastPath
    from .intent.router import Router
    from .orch.loop import NullSpeaker, Orchestrator

    stack = build_real_stack(cfg)
    provider = None
    if cfg.decide.provider == "mock":
        provider = MockDecisionProvider()
    else:
        from .decide.llm import OpenAICompatProvider

        provider = OpenAICompatProvider(
            base_url=cfg.decide.base_url, model=cfg.decide.model,
            api_key_env=cfg.decide.api_key_env, timeout_s=cfg.decide.timeout_s,
        )
    orchestrator = Orchestrator(
        cfg=cfg, executor=stack["executor"], observer=stack["observer"],
        router=Router(cfg), fastpath=FastPath(stack["appindex"]), provider=provider,
        appindex=stack["appindex"], policy=stack["policy"],
        speaker=NullSpeaker(), confirm_gate=None,
    )
    if dry:
        plan = _dry_plan(cfg, stack, text)
        return {"ok": True, "dry_run": True, "plan": plan}
    try:
        task = orchestrator.submit(text, source="cli")
        return {"ok": task.status in ("done", "cancelled"), "task": task.to_dict()}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _dry_plan(cfg: LayaConfig, stack, text: str) -> list[dict]:
    """Structured plan without execution: fast path, else a note that the
    decision model would be consulted with the current observation."""
    from .intent.fastpath import FastPath
    from .intent.router import Router

    router = Router(cfg)
    route = router.classify(text)
    plan: list[dict] = [{"route": route.kind.value, "utterance": text}]
    if route.kind.value == "command":
        fastpath = FastPath(stack["appindex"])
        actions = fastpath.match(text)
        if actions:
            plan.extend({"action": a.to_dict()} for a in actions)
        else:
            plan.append({
                "action": "<decision-model>",
                "note": "no deterministic fast path; the configured provider "
                        f"({cfg.decide.provider} @ {cfg.decide.model}) would choose the next action "
                        "from the live desktop observation",
            })
    return plan


# --------------------------------------------------------------------------- #
# inventory: the on-device baseline audit
# --------------------------------------------------------------------------- #

_RECORDED = Path(__file__).resolve().parent.parent.parent / "docs" / "recorded_specs.json"


def _inventory() -> dict:
    def sh(argv: list[str]) -> str:
        try:
            result = subprocess.run(argv, capture_output=True, text=True, timeout=15)
            return (result.stdout or result.stderr).strip()
        except (OSError, subprocess.SubprocessError) as exc:
            return f"(unavailable: {exc})"

    cpu = sh(["lscpu"])
    cpu_model = next((line.split(":", 1)[1].strip() for line in cpu.splitlines()
                      if line.startswith("Model name")), "")
    mem = sh(["free", "-h"]).splitlines()[1].split() if "free" in sh(["free", "-h"]) else []
    gpu = sh(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"])
    live = {
        "os": sh(["cat", "/etc/os-release"]),
        "kernel": sh(["uname", "-a"]),
        "cpu_model": cpu_model,
        "memory": sh(["free", "-h"]).splitlines()[1:2],
        "storage": sh(["lsblk", "-o", "NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT"]),
        "disk_usage": sh(["df", "-h", "/"]),
        "pci": sh(["lspci"]),
        "gpu": gpu if "unavailable" not in gpu else None,
        "session_type": os.environ.get("XDG_SESSION_TYPE", ""),
        "python": sh(["python3", "--version"]),
        "node": sh(["node", "--version"]),
        "audio_cards": sh(["cat", "/proc/asound/cards"]),
        "plasma": sh(["plasmashell", "--version"]),
    }
    recorded = {}
    if _RECORDED.is_file():
        recorded = json.loads(_RECORDED.read_text(encoding="utf-8")).get("recorded", {})
    conflicts = []
    if recorded:
        rec_cpu = str(recorded.get("cpu", ""))
        if rec_cpu and rec_cpu not in live["cpu_model"]:
            conflicts.append({"field": "cpu", "recorded": rec_cpu, "live": live["cpu_model"],
                              "resolution": "live value wins"})
        rec_gpu_mem = recorded.get("gpu_memory_gb")
        if rec_gpu_mem and gpu and "unavailable" not in gpu:
            conflicts.append({"field": "gpu_memory_gb", "recorded": rec_gpu_mem, "live": gpu})
    return {"live": live, "recorded": recorded, "conflicts": conflicts,
            "note": "read-only inventory; run this on the laptop and keep the output in docs/"}


# --------------------------------------------------------------------------- #
# benchmark: real measured numbers only
# --------------------------------------------------------------------------- #


def _benchmark(cfg: LayaConfig) -> dict:
    from .act.bundle import build_real_stack
    from .intent.fastpath import FastPath

    stack = build_real_stack(cfg)
    fastpath = FastPath(stack["appindex"])
    results: dict = {}
    utterances = ["open kate", "volume up", "scroll down", "switch window"]
    start = time.perf_counter()
    for text in utterances:
        fastpath.match(text)
    results["fastpath_avg_ms"] = round((time.perf_counter() - start) / len(utterances) * 1000, 3)
    start = time.perf_counter()
    snap = stack["observer"].snapshot()
    results["observation_ms"] = round((time.perf_counter() - start) * 1000, 1)
    results["observation_sources"] = snap.sources
    results["note"] = (
        "transcription/decision latencies are measured on-device when a microphone "
        "and provider are configured; run `laya doctor` to see which are available"
    )
    return results


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="laya", description="Laya AI - voice-controlled computer-use agent")
    parser.add_argument("--config", help="path to laya.toml")
    parser.add_argument("--version", action="version", version=f"laya {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("daemon", help="run the background agent (foreground process)")
    say = sub.add_parser("say", help="run one command through the engine")
    say.add_argument("text", nargs="+")
    say.add_argument("--dry", action="store_true", help="print the structured plan, execute nothing")
    say.add_argument("--json", action="store_true")
    sub.add_parser("repl", help="interactive text session")
    sub.add_parser("status")
    sub.add_parser("stop")
    trigger = sub.add_parser("trigger", help="send a hotkey event (bind me in KDE!)")
    trigger.add_argument("phase", choices=["press", "release", "toggle", "cancel"])
    confirm = sub.add_parser("confirm")
    confirm.add_argument("decision", choices=["yes", "no"])
    doctor = sub.add_parser("doctor", help="capability matrix")
    doctor.add_argument("--json", action="store_true")
    inventory = sub.add_parser("inventory", help="read-only system inventory + recorded-spec diff")
    inventory.add_argument("--json", action="store_true")
    bench = sub.add_parser("benchmark", help="measure real latencies")
    bench.add_argument("--json", action="store_true")
    install = sub.add_parser("install")
    install.add_argument("--autostart", action="store_true", help="add Laya to KDE autostart (explicit opt-in)")
    install.add_argument("--kwin-script", action="store_true", help="install the KWin shortcut script")

    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except Exception as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    if args.command == "daemon":
        setup_logging(cfg.general.log_level, cfg.log_file_path, cfg.general.log_json)
        from .service.daemon import LayaDaemon

        daemon = LayaDaemon(cfg)
        try:
            daemon.start()
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        daemon.run_forever()
        return 0

    if args.command == "say":
        text = " ".join(args.text)
        status = _connect_or_fail(cfg)
        if status and not args.dry:
            response = ControlServer.call(
                cfg.control_socket_path, {"cmd": "say", "text": text}, timeout_s=120
            )
            # wait for the task to finish for CLI feedback
            for _ in range(120):
                time.sleep(0.5)
                status = _connect_or_fail(cfg)
                if status and not status.get("active_task"):
                    break
            last = (status or {}).get("last_task") or {}
            payload = {"ok": bool(last), "task": last} if last else response
        else:
            payload = _run_local(cfg, text, args.dry)
        if args.json:
            print(json.dumps(payload, indent=2, default=str))
        else:
            task = payload.get("task") or {}
            if payload.get("dry_run"):
                print("DRY RUN - plan (nothing executed):")
                print(json.dumps(payload["plan"], indent=2))
            elif task:
                print(f"[{task.get('status')}] {task.get('summary', '')}")
                for step in task.get("steps", []):
                    print(f"  - {step.get('action')} -> {step.get('status')} ({step.get('verified')})")
            else:
                print(json.dumps(payload, indent=2, default=str))
        return 0 if payload.get("ok", True) else 1

    if args.command == "repl":
        print(f"Laya repl - type commands, 'quit' to exit (provider: {cfg.decide.provider})")
        while True:
            try:
                line = input("laya> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line:
                continue
            if line in ("quit", "exit"):
                break
            payload = _run_local(cfg, line, dry=False)
            task = payload.get("task") or {}
            print(f"[{task.get('status')}] {task.get('summary', payload.get('error', ''))}")
            for step in task.get("steps", []):
                print(f"  - {step.get('action')} -> {step.get('status')} ({step.get('verified')})")
        return 0

    if args.command == "status":
        status = _connect_or_fail(cfg)
        print(json.dumps(status or {"ok": False, "error": "daemon is not running"}, indent=2))
        return 0 if status else 1

    if args.command == "stop":
        try:
            print(json.dumps(ControlServer.call(cfg.control_socket_path, {"cmd": "stop"}), indent=2))
            return 0
        except (ConnectionError, OSError) as exc:
            print(f"cannot stop: {exc}", file=sys.stderr)
            return 1

    if args.command == "trigger":
        try:
            response = ControlServer.call(
                cfg.control_socket_path, {"cmd": "trigger", "phase": args.phase}, timeout_s=15
            )
            print(json.dumps(response))
            return 0
        except (ConnectionError, OSError) as exc:
            print(f"daemon not reachable: {exc}", file=sys.stderr)
            return 1

    if args.command == "confirm":
        try:
            response = ControlServer.call(
                cfg.control_socket_path, {"cmd": "confirm", "decision": args.decision}, timeout_s=10
            )
            print(json.dumps(response))
            return 0 if response.get("ok") else 1
        except (ConnectionError, OSError) as exc:
            print(f"daemon not reachable: {exc}", file=sys.stderr)
            return 1

    if args.command == "doctor":
        from .platform import capabilities_table, probe_all

        caps = probe_all()
        if args.json:
            print(json.dumps({k: vars(v) for k, v in caps.items()}, indent=2))
        else:
            print(f"Laya {__version__} - runtime capability matrix\n")
            print(capabilities_table(caps))
            missing = [k for k, c in caps.items() if not c.available]
            print(f"\n{len(caps) - len(missing)}/{len(caps)} capabilities available.")
            if missing:
                print("Missing ones map to optional extras - see docs/SETUP.md for the exact install commands.")
        return 0

    if args.command == "inventory":
        data = _inventory()
        if args.json:
            print(json.dumps(data, indent=2))
        else:
            print(json.dumps(data, indent=2))
        return 0

    if args.command == "benchmark":
        results = _benchmark(cfg)
        print(json.dumps(results, indent=2))
        return 0

    if args.command == "install":
        done_any = False
        if args.autostart:
            autostart = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "autostart" / "laya.desktop"
            autostart.parent.mkdir(parents=True, exist_ok=True)
            autostart.write_text(
                "[Desktop Entry]\nType=Application\nName=Laya AI\nExec=laya daemon\n"
                "X-GNOME-Autostart-enabled=false\nOnlyShowIn=KDE;\n"
                "Comment=Laya voice agent (installed by `laya install --autostart`)\n",
                encoding="utf-8",
            )
            print(f"autostart entry written: {autostart} (remove the file to undo)")
            done_any = True
        if args.kwin_script:
            from .voice.hotkey import KWinScriptTrigger

            ok, message = KWinScriptTrigger.install()
            print(message)
            done_any = done_any or ok
        if not done_any:
            print("nothing to install - pass --autostart and/or --kwin-script")
            return 1
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
