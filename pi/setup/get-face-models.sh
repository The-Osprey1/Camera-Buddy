#!/bin/bash
# Downloads optional stronger offline face recognition and multi-scale fake-face
# models (see desk_presence/faces.py) into /opt/desk-presence/models, and verifies
# every file against its pinned SHA-256 fingerprint.
# Files already there and valid are skipped, so this is safe to run again.
# Without these files, face unlock falls back cleanly to the base models from get-models.sh.
#   sudo /opt/desk-presence/setup/get-face-models.sh
set -uo pipefail

DEST="${DESK_MODELS_DIR:-/opt/desk-presence/models}"
if [ "$(id -u)" -ne 0 ]; then
    echo "Please run with sudo."
    exit 1
fi
mkdir -p "$DEST"

# Pinned commits:
# - InsightFace buffalo_s MobileFaceNet (WebFace600K, 512-D ArcFace, opset 11, ~13.6 MB)
ARC_BASE=https://huggingface.co/deepghs/insightface/resolve/4e1f33d3fe0e50a0945f3a53ab94ae8977ae7ddb/buffalo_s
# - Silent-Face-Anti-Spoofing multi-scale models (2.7x and 4.0x crops, opset 11, ~1.7 MB each)
FAS_BASE=https://raw.githubusercontent.com/QingHeYang/Silent-Face-Anti-Spoofing-onnx/584d4421d7ac42c59e640796f46e886b0095367a/onnx

# name, then pinned URL, then verified SHA-256 fingerprint.
MODELS=(
    "w600k_mbf.onnx $ARC_BASE/w600k_mbf.onnx 9cc6e4a75f0e2bf0b1aed94578f144d15175f357bdc05e815e5c4a02b319eb4f"
    "2.7_80x80_MiniFASNetV2.onnx $FAS_BASE/2.7_80x80_MiniFASNetV2.onnx 0cbe5caec95c31de9d2ef845cb85407d76aecd1b6a2c0e343f7d35306bfbccb8"
    "4_0_0_80x80_MiniFASNetV1SE.onnx $FAS_BASE/4_0_0_80x80_MiniFASNetV1SE.onnx a25886a85cdcfa2c4ea23edb71de35f250c17827b4cadd253a972b28c80fdf1e"
)

FAILED=no
for entry in "${MODELS[@]}"; do
    read -r name url sum <<<"$entry"
    if echo "$sum  $DEST/$name" | sha256sum -c --status 2>/dev/null; then
        continue
    fi
    echo "Downloading the optional face model $name..."
    if curl -fsSL --max-time 300 -o "$DEST/$name.part" "$url" &&
        echo "$sum  $DEST/$name.part" | sha256sum -c --status; then
        mv "$DEST/$name.part" "$DEST/$name"
    else
        rm -f "$DEST/$name.part"
        echo "Couldn't download $name (is the Pi online?). Base face models still work."
        FAILED=yes
    fi
done
chmod 644 "$DEST"/*.onnx 2>/dev/null
[ "$FAILED" = no ]
