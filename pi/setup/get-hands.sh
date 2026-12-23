#!/bin/bash
# Installs hand tracking (see desk_presence/hands.py): Google's MediaPipe in its own
# Python folder, /opt/desk-presence/hands-venv, plus its gesture model in
# /opt/desk-presence/models. Raspberry Pi OS's own Python and packages are left alone.
# Already installed and correct? Then this is quick. Needs the Pi online (about 200 MB).
#   sudo /opt/desk-presence/setup/get-hands.sh
#
# Why it brings its own Python: MediaPipe 1.x for 64-bit Arm needs the processor's
# encryption instructions, which the Pi 4 doesn't have, so it crashes on start
# ("illegal instruction"). MediaPipe 0.10.18 runs on a Pi 4, but only on Python 3.12
# or older, and Raspberry Pi OS Trixie has 3.13. So this uses uv (a Python installer)
# to fetch a standalone Python 3.12 into /opt/desk-presence/python.
set -uo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "Please run with sudo."
    exit 1
fi
VENV="${DESK_HANDS_VENV:-/opt/desk-presence/hands-venv}"
MODELS="${DESK_MODELS_DIR:-/opt/desk-presence/models}"
BASE="$(dirname "$VENV")"
UV_VENV="$BASE/uv-tool"
# Change this when anything below changes, so every Pi installs it afresh.
STAMP_NAME=.installed-3
STAMP="$VENV/$STAMP_NAME"
PYTHON_VERSION=3.12
UV_VERSION=0.14.0
# MediaPipe last, with no dependencies of its own: its list asks for the full OpenCV
# and a sound library it doesn't use here.
PACKAGES=(
    numpy==1.26.4 opencv-python-headless==4.10.0.84 matplotlib==3.9.4
    absl-py==2.1.0 attrs==24.2.0 flatbuffers==24.3.25 protobuf==4.25.5
)
MEDIAPIPE=mediapipe==0.10.18
MODEL_URL=https://storage.googleapis.com/mediapipe-models/gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task
MODEL_SUM=97952348cf6a6a4915c2ea1496b4b37ebabc50cbbf80571435643c455f2b0482
MODEL="$MODELS/gesture_recognizer.task"
# The face model behind winks and smiles (expressions.py), run by the same Python folder.
FACE_URL=https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task
FACE_SUM=64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff
FACE_MODEL="$MODELS/face_landmarker.task"

FAILED=no
if [ "$(uname -m)" != aarch64 ]; then
    echo "Hand tracking needs 64-bit Raspberry Pi OS; gestures will use the body points only."
    exit 1
fi

mkdir -p "$MODELS"
if ! echo "$MODEL_SUM  $MODEL" | sha256sum -c --status 2>/dev/null; then
    echo "Downloading the hand gesture model..."
    if curl -fsSL --max-time 300 -o "$MODEL.part" "$MODEL_URL" &&
        echo "$MODEL_SUM  $MODEL.part" | sha256sum -c --status; then
        mv "$MODEL.part" "$MODEL"
        chmod 644 "$MODEL"
    else
        rm -f "$MODEL.part"
        echo "Couldn't download the hand gesture model (is the Pi online?)."
        FAILED=yes
    fi
fi
if ! echo "$FACE_SUM  $FACE_MODEL" | sha256sum -c --status 2>/dev/null; then
    echo "Downloading the face model (for winks and smiles)..."
    if curl -fsSL --max-time 300 -o "$FACE_MODEL.part" "$FACE_URL" &&
        echo "$FACE_SUM  $FACE_MODEL.part" | sha256sum -c --status; then
        mv "$FACE_MODEL.part" "$FACE_MODEL"
        chmod 644 "$FACE_MODEL"
    else
        rm -f "$FACE_MODEL.part"
        echo "Couldn't download the face model; Buddy won't see winks or smiles."
        FAILED=yes
    fi
fi

# Loads the model for real: a MediaPipe build this processor can't run crashes here.
SELF_TEST='
import sys
from mediapipe.tasks.python import BaseOptions, vision
vision.GestureRecognizer.create_from_options(vision.GestureRecognizerOptions(
    base_options=BaseOptions(model_asset_path=sys.argv[1]), running_mode=vision.RunningMode.VIDEO))
'

install_hands() {
    rm -rf "$VENV.new"
    # uv, in a small folder of its own. PIP_CONFIG_FILE=/dev/null: only the official
    # package index, which has the 64-bit builds.
    if [ ! -x "$UV_VENV/bin/uv" ]; then
        rm -rf "$UV_VENV"
        python3 -m venv "$UV_VENV" &&
            PIP_CONFIG_FILE=/dev/null "$UV_VENV/bin/pip" install --quiet --disable-pip-version-check \
                --no-cache-dir --only-binary=:all: "uv==$UV_VERSION" || return 1
    fi
    export UV_PYTHON_INSTALL_DIR="$BASE/python" UV_CACHE_DIR="$BASE/.uv-cache" UV_NO_CONFIG=1
    "$UV_VENV/bin/uv" python install --quiet "$PYTHON_VERSION" &&
        "$UV_VENV/bin/uv" venv --quiet --python "$PYTHON_VERSION" --python-preference only-managed "$VENV.new" &&
        "$UV_VENV/bin/uv" pip install --quiet --python "$VENV.new/bin/python" --only-binary :all: \
            --index-url https://pypi.org/simple "${PACKAGES[@]}" &&
        "$UV_VENV/bin/uv" pip install --quiet --python "$VENV.new/bin/python" --only-binary :all: \
            --index-url https://pypi.org/simple --no-deps "$MEDIAPIPE" || return 1
    rm -rf "$BASE/.uv-cache"
    # Everyone may read it (the service runs as your account).
    chmod -R a+rX "$BASE/python" "$VENV.new"
    if [ -f "$MODEL" ]; then
        MPLCONFIGDIR=/tmp "$VENV.new/bin/python" -c "$SELF_TEST" "$MODEL" >/dev/null 2>&1
    else
        MPLCONFIGDIR=/tmp "$VENV.new/bin/python" -c 'from mediapipe.tasks.python import vision' >/dev/null 2>&1
    fi
}

if [ ! -f "$STAMP" ]; then
    # Debian/Ubuntu minimal images ship venv without ensurepip until python3-venv is installed.
    if ! python3 -c 'import ensurepip' >/dev/null 2>&1; then
        echo "Hand tracking needs python3-venv (run: sudo apt-get install -y python3-venv). Gestures will use the body points only."
        FAILED=yes
    else
        echo "Installing hand tracking (MediaPipe with its own Python 3.12). This takes a few minutes..."
        if install_hands; then
            touch "$VENV.new/$STAMP_NAME"
            rm -rf "$VENV.old"
            [ -e "$VENV" ] && mv "$VENV" "$VENV.old"
            mv "$VENV.new" "$VENV"
            rm -rf "$VENV.old"
            sync
        else
            rm -rf "$VENV.new" "$BASE/.uv-cache"
            echo "Couldn't install hand tracking (is the Pi online?). Gestures will use the body points only."
            FAILED=yes
        fi
    fi
fi
[ "$FAILED" = no ]
