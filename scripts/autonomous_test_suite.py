#!/usr/bin/env python3
"""Autonomous End-to-End Test Suite for Laya AI.

Executes real desktop actions, real audio STT transcription, and daemon lifecycle
tests, verifying every result with live evidence and saving a structured JSON report.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

# Ensure project src is in sys.path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from laya.config import LayaConfig
from laya.observe.kwin import KWinController
from laya.platform import probe_all
from laya.service.control import ControlServer
from laya.stt.whisper_local import FasterWhisperTranscriber

EVIDENCE_DIR = Path("/home/rai/Anti-Gravity/evidence/laya")
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
REPORT_FILE = EVIDENCE_DIR / "autonomous_test_report.json"


def get_current_volume() -> int | None:
    """Read default sink volume percentage from pactl."""
    try:
        r = subprocess.run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], capture_output=True, text=True, timeout=5)
        m = re.search(r"(\d+)%", r.stdout)
        return int(m.group(1)) if m else None
    except Exception:
        return None


def set_volume(percent: int) -> bool:
    """Set default sink volume via pactl."""
    try:
        r = subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{percent}%"], capture_output=True, timeout=5)
        return r.returncode == 0
    except Exception:
        return False


def run_laya_say(text: str) -> dict:
    """Execute 'laya say <text>' via CLI."""
    laya_bin = str(ROOT / ".venv" / "bin" / "laya")
    env = dict(os.environ)
    env["PATH"] = f"{ROOT}/.venv/bin:{env.get('PATH', '')}"
    r = subprocess.run([laya_bin, "say", text], capture_output=True, text=True, timeout=30, env=env)
    return {
        "command": f"laya say \"{text}\"",
        "returncode": r.returncode,
        "stdout": r.stdout.strip(),
        "stderr": r.stderr.strip(),
    }


def main() -> int:
    report = {
        "test_run_timestamp": datetime.now().isoformat(),
        "project_root": str(ROOT),
        "results": {},
        "overall_success": True,
    }

    print("=" * 70)
    print(" LAYA AI - AUTONOMOUS END-TO-END TEST EXECUTION ")
    print("=" * 70)

    # -------------------------------------------------------------------------
    # TEST 1: Capabilities Matrix
    # -------------------------------------------------------------------------
    print("\n[TEST 1/5] Checking System Capability Matrix...")
    caps = probe_all()
    avail = {k: v.available for k, v in caps.items()}
    avail_count = sum(1 for v in caps.values() if v.available)
    total_count = len(caps)
    print(f"  Result: {avail_count}/{total_count} capabilities available.")
    report["results"]["capabilities"] = {
        "available_count": avail_count,
        "total_count": total_count,
        "capabilities": {k: {"available": v.available, "reason": v.reason} for k, v in caps.items()},
        "passed": avail_count >= 20,
    }

    # -------------------------------------------------------------------------
    # TEST 2: Speech-to-Text Pipeline (Faster-Whisper on CPU int8)
    # -------------------------------------------------------------------------
    print("\n[TEST 2/5] Testing Speech Recognition Pipeline...")
    sample_wav = "/home/rai/Projects/token-workflow/venv/lib/python3.14/site-packages/litellm/litellm_core_utils/audio_utils/audio_health_check.wav"
    stt_passed = False
    stt_data = {}
    if os.path.exists(sample_wav):
        cfg = LayaConfig()
        transcriber = FasterWhisperTranscriber(cfg)
        with wave.open(sample_wav, "rb") as wf:
            pcm = wf.readframes(wf.getnframes())
            sr = wf.getframerate()
        t0 = time.time()
        transcript = transcriber.transcribe(pcm, sr)
        latency = time.time() - t0
        stt_passed = bool(transcript.text)
        print(f"  Transcribed: {transcript.text!r} (Latency: {latency:.2f}s, Backend: {transcript.backend})")
        stt_data = {
            "text": transcript.text,
            "latency_s": latency,
            "backend": transcript.backend,
            "passed": stt_passed,
        }
    else:
        stt_data = {"passed": False, "error": f"Audio file not found at {sample_wav}"}
    report["results"]["stt_pipeline"] = stt_data

    # -------------------------------------------------------------------------
    # TEST 3: Live Application Launch & KWin Window Verification
    # -------------------------------------------------------------------------
    print("\n[TEST 3/5] Testing Live Application Launch & Window Detection ('open kate')...")
    kwin = KWinController()
    windows_before = kwin.windows()
    launch_res = run_laya_say("open kate")
    print(f"  Command output: {launch_res['stdout'][:120]}")

    # Verify window appeared
    kate_found = False
    kate_window_info = {}
    deadline = time.time() + 8.0
    while time.time() < deadline:
        for w in kwin.windows():
            if "kate" in (w.app_id + " " + w.app_name + " " + w.title).lower():
                kate_found = True
                kate_window_info = {"id": w.window_id, "title": w.title, "app_id": w.app_id, "focused": w.focused}
                break
        if kate_found:
            break
        time.sleep(0.4)

    print(f"  Window verified in KWin: {kate_found} -> {kate_window_info}")

    # Clean up Kate window
    kwin.close("kate")
    subprocess.run(["pkill", "-f", "/usr/bin/kate"], capture_output=True)

    report["results"]["app_launch_verify"] = {
        "command": "open kate",
        "cli_result": launch_res,
        "window_detected": kate_found,
        "window_info": kate_window_info,
        "passed": kate_found and launch_res["returncode"] == 0,
    }

    # -------------------------------------------------------------------------
    # TEST 4: Live Audio Volume Adjustment
    # -------------------------------------------------------------------------
    print("\n[TEST 4/5] Testing Audio Volume Control ('volume up')...")
    init_vol = get_current_volume()
    vol_res = run_laya_say("volume up")
    time.sleep(0.5)
    new_vol = get_current_volume()
    print(f"  Initial volume: {init_vol}%, New volume: {new_vol}%")

    # Restore initial volume
    if init_vol is not None:
        set_volume(init_vol)
        restored_vol = get_current_volume()
        print(f"  Restored volume to: {restored_vol}%")

    vol_passed = (init_vol is not None and new_vol is not None and new_vol != init_vol)
    report["results"]["volume_control"] = {
        "initial_volume_pct": init_vol,
        "new_volume_pct": new_vol,
        "cli_result": vol_res,
        "passed": vol_passed,
    }

    # -------------------------------------------------------------------------
    # TEST 5: Background Daemon Lifecycle & Control Socket
    # -------------------------------------------------------------------------
    print("\n[TEST 5/5] Testing Daemon Background Lifecycle & Control Socket...")
    cfg = LayaConfig()
    laya_bin = str(ROOT / ".venv" / "bin" / "laya")
    env = dict(os.environ)
    env["PATH"] = f"{ROOT}/.venv/bin:{env.get('PATH', '')}"

    # Stop any running instance first
    subprocess.run([laya_bin, "stop"], capture_output=True, env=env)
    time.sleep(1.0)

    # Start daemon
    daemon_proc = subprocess.Popen([laya_bin, "daemon"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)

    # Wait for control socket
    socket_up = False
    status_data = {}
    for _ in range(30):
        try:
            status_data = ControlServer.call(cfg.control_socket_path, {"cmd": "status"}, timeout_s=2)
            if status_data.get("ok"):
                socket_up = True
                break
        except Exception:
            pass
        time.sleep(0.3)

    print(f"  Daemon started: socket responsive = {socket_up}, status = {status_data}")

    # Check health.json
    health_file = cfg.health_file_path
    health_exists = health_file.exists()
    health_data = {}
    if health_exists:
        try:
            health_data = json.loads(health_file.read_text(encoding="utf-8"))
        except Exception as exc:
            health_data = {"error": str(exc)}
    print(f"  Health file exists ({health_file}): {health_exists}")

    # Stop daemon
    stop_res = subprocess.run([laya_bin, "stop"], capture_output=True, text=True, env=env)
    time.sleep(1.0)
    daemon_dead = not cfg.control_socket_path.exists()
    print(f"  Daemon stopped: {daemon_dead}")

    report["results"]["daemon_lifecycle"] = {
        "socket_responsive": socket_up,
        "status_response": status_data,
        "health_file_exists": health_exists,
        "health_data": health_data,
        "stopped_cleanly": daemon_dead,
        "passed": socket_up and health_exists and daemon_dead,
    }

    # -------------------------------------------------------------------------
    # Final Summary
    # -------------------------------------------------------------------------
    all_passed = all(r.get("passed", False) for r in report["results"].values())
    report["overall_success"] = all_passed

    # Write report
    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print("\n" + "=" * 70)
    print(f" ALL TESTS COMPLETED. Overall Result: {'PASSED' if all_passed else 'FAILED'}")
    print(f" Evidence Report Saved To: {REPORT_FILE}")
    print("=" * 70)

    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
