#!/bin/bash
# Installs the newest desk presence program from GitHub, if the Pi is online.
# desk-check and desk-face run this first (with --auto and your settings file), so fixes
# arrive by themselves while you set up. Once practice_mode is false they stop doing that:
# whatever this downloads runs as administrator on the Pi that locks and unlocks your PC,
# so from then on it only happens when you type it yourself.
#   sudo /opt/desk-presence/setup/update.sh [branch]
# It follows the branch it was last given (main if none), and goes back to main
# once that branch has been merged and deleted.
set -uo pipefail

REPO=The-Osprey1/Camera-Buddy
DEST="${DESK_DEST:-/opt/desk-presence}"
if [ "$(id -u)" -ne 0 ]; then
    echo "Please run with sudo."
    exit 1
fi
if [ "${1:-}" = --auto ]; then
    if python3 -I -c 'import sys, tomllib
with open(sys.argv[1], "rb") as f:
    sys.exit(0 if tomllib.load(f).get("practice_mode") is False else 1)' "${2:-}" 2>/dev/null; then
        echo "Real locking is on, so this didn't look for a new version. To update, type:"
        echo "  sudo /opt/desk-presence/setup/update.sh"
        exit 0
    fi
    shift $#
fi
BRANCH="${1:-$(cat "$DEST/branch" 2>/dev/null || echo main)}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

download() {
    curl -fsSL --max-time 60 -o "$TMP/code.tar.gz" "https://github.com/$REPO/archive/refs/heads/$1.tar.gz"
}
if ! download "$BRANCH"; then
    if [ "$BRANCH" = main ] || ! download main; then
        echo "Couldn't reach GitHub, so using the desk presence version already installed."
        exit 0
    fi
    BRANCH=main
fi
if ! tar xzf "$TMP/code.tar.gz" -C "$TMP"; then
    echo "The download was damaged, so using the desk presence version already installed."
    exit 0
fi
NEW="$(echo "$TMP"/*/pi)"
if [ ! -d "$NEW/desk_presence" ] || [ ! -d "$NEW/setup" ]; then
    echo "The download did not contain the expected pi folder, so using the desk presence version already installed."
    exit 0
fi
# GitHub's download names the commit it came from.
VERSION="$(python3 -I -c 'import sys, tarfile; print(tarfile.open(sys.argv[1]).pax_headers.get("comment", "")[:7])' \
    "$TMP/code.tar.gz" 2>/dev/null)"

if diff -rq -x __pycache__ "$NEW/desk_presence" "$DEST/desk_presence" >/dev/null 2>&1 &&
    diff -rq "$NEW/setup" "$DEST/setup" >/dev/null 2>&1; then
    echo "Desk presence is up to date (version ${VERSION:-unknown})."
    MODELS_DIR="${DESK_MODELS_DIR:-$DEST/models}"
    HANDS_VENV="${DESK_HANDS_VENV:-$DEST/hands-venv}"
    if [ ! -f "$MODELS_DIR/face_detection_yunet_2023mar.onnx" ] && [ -f "$DEST/setup/get-models.sh" ]; then
        echo "Face models missing; downloading..."
        bash "$DEST/setup/get-models.sh" || echo "Face unlock will work once they're downloaded: type desk-face when the Pi is online."
    fi
    if { [ ! -f "$HANDS_VENV/.installed-3" ] || [ ! -f "$MODELS_DIR/face_landmarker.task" ]; } && [ -f "$DEST/setup/get-hands.sh" ]; then
        echo "Hand tracking or face expression model missing; setting up..."
        bash "$DEST/setup/get-hands.sh" || echo "Gestures will use the body points only until hand tracking installs."
    fi
    if [ ! -f "$MODELS_DIR/object_detection_nanodet_2022nov.onnx" ] && [ -f "$DEST/setup/get-objects.sh" ]; then
        echo "Desk object model missing; downloading..."
        bash "$DEST/setup/get-objects.sh" || echo "Desk objects stay off until the model downloads."
    fi
else
    echo "Installing the newest desk presence (version ${VERSION:-unknown})..."
    if ! bash "$NEW/setup/install.sh" >"$TMP/install.log" 2>&1; then
        cat "$TMP/install.log"
        echo "The update stopped with an error (see above)."
        exit 1
    fi
    grep "Restart the Pi" "$TMP/install.log"
    echo "Installed."
fi
printf '%s\n' "$BRANCH" >"$DEST/branch.new" && mv "$DEST/branch.new" "$DEST/branch"
printf '%s\n' "${VERSION:-unknown}" >"$DEST/version.new" && mv "$DEST/version.new" "$DEST/version"
