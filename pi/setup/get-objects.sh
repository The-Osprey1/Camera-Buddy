#!/bin/bash
# Downloads the small offline desk-object model (NanoDet-Plus 416, COCO) used by
# desk_presence/object_worker.py into /opt/desk-presence/models, and verifies its
# SHA-256 checksum. Files already there and valid are skipped.
#   sudo /opt/desk-presence/setup/get-objects.sh
set -uo pipefail

DEST="${DESK_MODELS_DIR:-/opt/desk-presence/models}"
if [ "$(id -u)" -ne 0 ]; then
    echo "Please run with sudo."
    exit 1
fi
mkdir -p "$DEST"

# Pinned OpenCV Zoo commit (same commit used by get-models.sh).
# NanoDet-m-plus-1.5x_416 (FP32 ONNX, opset 11, static 1x3x416x416): runs natively
# in OpenCV DNN on both Raspberry Pi OS Bookworm (OpenCV 4.6) and Trixie (4.8+).
ZOO=https://media.githubusercontent.com/media/opencv/opencv_zoo/48b10fa505aeb51fbd127fc60a5c660040e823b7/models
# name, then where it comes from, then its verified SHA-256 fingerprint.
MODELS=(
    "object_detection_nanodet_2022nov.onnx $ZOO/object_detection_nanodet/object_detection_nanodet_2022nov.onnx 4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186"
)

FAILED=no
for entry in "${MODELS[@]}"; do
    read -r name url sum <<<"$entry"
    if echo "$sum  $DEST/$name" | sha256sum -c --status 2>/dev/null; then
        continue
    fi
    echo "Downloading the desk object model $name..."
    if curl -fsSL --max-time 300 -o "$DEST/$name.part" "$url" &&
        echo "$sum  $DEST/$name.part" | sha256sum -c --status; then
        mv "$DEST/$name.part" "$DEST/$name"
        chmod 644 "$DEST/$name"
    else
        rm -f "$DEST/$name.part"
        echo "Couldn't download $name (is the Pi online?). Desk object detection needs it."
        FAILED=yes
    fi
done
[ "$FAILED" = no ]
