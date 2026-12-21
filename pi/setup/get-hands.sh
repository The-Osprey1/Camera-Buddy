#!/bin/bash
# Installs hand tracking (see desk_presence/hands.py): Google's MediaPipe in its own
# Python folder, /opt/desk-presence/hands-venv, plus its gesture model in
# /opt/desk-presence/models. Raspberry Pi OS's own Python packages are left alone.
# Already installed and correct? Then this is quick. Needs the Pi online (about 100 MB).
#   sudo /opt/desk-presence/setup/get-hands.sh
set -uo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "Please run with sudo."
    exit 1
fi
VENV="${DESK_HANDS_VENV:-/opt/desk-presence/hands-venv}"
MODELS="${DESK_MODELS_DIR:-/opt/desk-presence/models}"
# Change this when the package list below changes, so every Pi installs it afresh.
STAMP="$VENV/.installed-2"
# MediaPipe 1.5 has 64-bit Raspberry Pi builds for any Python 3; these versions work
# with Python 3.11 (Bookworm) to 3.13 (Trixie). MediaPipe first, then what it needs
# (its own list asks for the full OpenCV and a sound library it doesn't use here).
PACKAGES=(
    mediapipe==1.5.0 numpy==2.3.5 opencv-python-headless==5.1.0.95 matplotlib==3.11.2
    absl-py==2.5.1 certifi==2026.11.20 flatbuffers==25.12.19
)
MODEL_URL=https://storage.googleapis.com/mediapipe-models/gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task
MODEL_SUM=97952348cf6a6a4915c2ea1496b4b37ebabc50cbbf80571435643c455f2b0482

FAILED=no
if [ "$(uname -m)" != aarch64 ]; then
    echo "Hand tracking needs 64-bit Raspberry Pi OS; gestures will use the body points only."
    exit 1
fi
if ! python3 -c 'import sys; sys.exit(not (3, 11) <= sys.version_info[:2] <= (3, 13))'; then
    echo "Hand tracking needs Python 3.11 to 3.13 (this Pi has $(python3 -V)); gestures will use the body points only."
    exit 1
fi

if [ ! -f "$STAMP" ]; then
    # Debian/Ubuntu minimal images ship venv without ensurepip until python3-venv is installed.
    if ! python3 -c 'import ensurepip' >/dev/null 2>&1; then
        echo "Hand tracking needs python3-venv (run: sudo apt-get install -y python3-venv). Gestures will use the body points only."
        FAILED=yes
    else
        echo "Installing hand tracking (MediaPipe). This takes a few minutes..."
        rm -rf "$VENV.new"
        # PIP_CONFIG_FILE=/dev/null: only the official package index, which has the 64-bit builds.
        if python3 -m venv "$VENV.new" &&
            PIP_CONFIG_FILE=/dev/null "$VENV.new/bin/pip" install --quiet --disable-pip-version-check --no-cache-dir --only-binary=:all: \
                "${PACKAGES[@]:1}" &&
            PIP_CONFIG_FILE=/dev/null "$VENV.new/bin/pip" install --quiet --disable-pip-version-check --no-cache-dir --only-binary=:all: \
                --no-deps "${PACKAGES[0]}" &&
            MPLCONFIGDIR=/tmp "$VENV.new/bin/python" -c 'from mediapipe.tasks.python import vision' 2>/dev/null; then
            touch "$VENV.new/.installed-2"
            rm -rf "$VENV.old"
            [ -e "$VENV" ] && mv "$VENV" "$VENV.old"
            mv "$VENV.new" "$VENV"
            rm -rf "$VENV.old"
            sync
        else
            rm -rf "$VENV.new"
            echo "Couldn't install hand tracking (is the Pi online?). Gestures will use the body points only."
            FAILED=yes
        fi
    fi
fi

mkdir -p "$MODELS"
if ! echo "$MODEL_SUM  $MODELS/gesture_recognizer.task" | sha256sum -c --status 2>/dev/null; then
    echo "Downloading the hand gesture model..."
    if curl -fsSL --max-time 300 -o "$MODELS/gesture_recognizer.task.part" "$MODEL_URL" &&
        echo "$MODEL_SUM  $MODELS/gesture_recognizer.task.part" | sha256sum -c --status; then
        mv "$MODELS/gesture_recognizer.task.part" "$MODELS/gesture_recognizer.task"
        chmod 644 "$MODELS/gesture_recognizer.task"
    else
        rm -f "$MODELS/gesture_recognizer.task.part"
        echo "Couldn't download the hand gesture model (is the Pi online?)."
        FAILED=yes
    fi
fi
[ "$FAILED" = no ]
