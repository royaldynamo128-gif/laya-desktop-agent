#!/usr/bin/env bash
# ==============================================================================
# Laya AI - Self-Testing Interactive Launcher
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

cd "$PROJECT_ROOT"

if [ -d "$PROJECT_ROOT/.venv" ]; then
    export PATH="$PROJECT_ROOT/.venv/bin:$PATH"
fi

if [ -z "${YDOTOOL_SOCKET:-}" ]; then
    if [ -S "/run/user/$(id -u)/.ydotool_socket" ]; then
        export YDOTOOL_SOCKET="/run/user/$(id -u)/.ydotool_socket"
    fi
fi

while true; do
    echo ""
    echo "============================================================"
    echo "         LAYA AI - INTERACTIVE SELF-TESTING MENU            "
    echo "============================================================"
    echo " 1) Test Microphone & Local Whisper Transcription"
    echo " 2) Test App Launch ('open kate')"
    echo " 3) Test Web Search ('open youtube and search for jazz')"
    echo " 4) Test Window Switch ('switch window')"
    echo " 5) Test Volume Adjustment ('volume up')"
    echo " 6) Interactive Text REPL (type commands live)"
    echo " 7) Start Background Daemon & View Live Logs (Foreground)"
    echo " 8) Trigger Daemon Voice Recording ('laya trigger toggle')"
    echo " 9) Run System Capability Matrix ('laya doctor')"
    echo "10) Run Latency Benchmarks ('laya benchmark')"
    echo " q) Quit"
    echo "============================================================"
    read -rp "Select an option [1-10, q]: " choice

    case "$choice" in
        1)
            python "$PROJECT_ROOT/scripts/test_voice_interactive.py"
            ;;
        2)
            echo ""
            echo ">>> Running: laya say 'open kate'"
            laya say "open kate"
            ;;
        3)
            echo ""
            echo ">>> Running: laya say 'open youtube and search for jazz'"
            laya say "open youtube and search for jazz"
            ;;
        4)
            echo ""
            echo ">>> Running: laya say 'switch window'"
            laya say "switch window"
            ;;
        5)
            echo ""
            echo ">>> Running: laya say 'volume up'"
            laya say "volume up"
            ;;
        6)
            echo ""
            echo ">>> Starting interactive REPL. Type 'help' or 'exit' when done."
            laya repl
            ;;
        7)
            echo ""
            echo ">>> Starting Laya daemon in foreground. Press Ctrl+C to stop."
            laya daemon
            ;;
        8)
            echo ""
            echo ">>> Sending toggle trigger to daemon..."
            laya trigger toggle
            ;;
        9)
            echo ""
            laya doctor
            ;;
        10)
            echo ""
            laya benchmark
            ;;
        q|Q|exit)
            echo "Goodbye!"
            break
            ;;
        *)
            echo "Invalid option. Please choose 1-10 or q."
            ;;
    esac
done
