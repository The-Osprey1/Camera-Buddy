"""Offline desk-object detection worker, run by objects.ObjectTracker.

    python3 -m desk_presence.object_worker MODEL [--threads 2] [--nms 0.55] [--thresholds JSON]

Reads BGR pictures from stdin, runs NanoDet-Plus (COCO, ONNX) via OpenCV DNN on
the Pi's CPU, and writes one line of JSON per picture to stdout. Standard output
fd 1 is reserved strictly for protocol JSON; stray library output goes to stderr.
Pictures stay in memory and are never written to disk; zero network calls.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Callable, Sequence

import numpy as np

from desk_presence.objects import (
    COCO_TARGETS,
    TARGET_LABELS,
    DetectedObject,
    encode_objects,
    read_frame,
)

INPUT_SIZE = 416
STRIDES = (8, 16, 32)
REG_MAX = 7
NUM_CLASSES = 80
REG_CHANNELS = 4 * (REG_MAX + 1)

# NanoDet-Plus normalization constants from OpenCV Zoo (object_detection_nanodet/nanodet.py).
MEAN = np.array([103.53, 116.28, 123.675], dtype=np.float32).reshape(1, 1, 3)
STD = np.array([57.375, 57.12, 58.395], dtype=np.float32).reshape(1, 1, 3)
PROJECT = np.arange(REG_MAX + 1, dtype=np.float32)

DEFAULT_THRESHOLDS: dict[str, float] = {
    "cell phone": 0.45,
    "cup": 0.40,
    "bottle": 0.40,
    "book": 0.40,
}


def letterbox_params(height: int, width: int, target_size: int = INPUT_SIZE) -> tuple[int, int, int, int]:
    """Compute (top, left, new_h, new_w) to fit (height, width) inside a square target."""
    if height <= 0 or width <= 0 or target_size <= 0:
        raise ValueError(f"invalid dimensions ({height}x{width} -> {target_size})")
    if height == width:
        return 0, 0, target_size, target_size
    if height > width:
        new_h = target_size
        new_w = max(1, int(round(target_size * width / height)))
        top = 0
        left = (target_size - new_w) // 2
    else:
        new_w = target_size
        new_h = max(1, int(round(target_size * height / width)))
        left = 0
        top = (target_size - new_h) // 2
    return top, left, new_h, new_w


def _numpy_resize(image: np.ndarray, new_w: int, new_h: int) -> np.ndarray:
    """Nearest-neighbor resize fallback for pure-numpy tests without OpenCV."""
    h, w = image.shape[:2]
    ys = np.minimum((np.arange(new_h) * h) // new_h, h - 1)
    xs = np.minimum((np.arange(new_w) * w) // new_w, w - 1)
    return image[np.ix_(ys, xs)]


def letterbox(
    bgr_image: np.ndarray,
    target_size: int = INPUT_SIZE,
    resize_fn: Callable[[np.ndarray, int, int], np.ndarray] | None = None,
) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    """Convert BGR to RGB and letterbox into a (target_size, target_size, 3) uint8 canvas."""
    if bgr_image.ndim == 2:
        rgb = np.stack([bgr_image, bgr_image, bgr_image], axis=-1)
    elif bgr_image.ndim == 3 and bgr_image.shape[2] >= 3:
        rgb = bgr_image[:, :, 2::-1]  # BGR(A) -> RGB
    else:
        raise ValueError(f"unsupported image shape {bgr_image.shape}")

    h, w = rgb.shape[:2]
    top, left, new_h, new_w = letterbox_params(h, w, target_size)
    if (new_h, new_w) == (h, w):
        resized = np.ascontiguousarray(rgb, dtype=np.uint8)
    elif resize_fn is not None:
        resized = resize_fn(np.ascontiguousarray(rgb, dtype=np.uint8), new_w, new_h)
    else:
        resized = _numpy_resize(rgb, new_w, new_h)

    canvas = np.zeros((target_size, target_size, 3), dtype=np.uint8)
    canvas[top : top + new_h, left : left + new_w] = resized
    return canvas, (top, left, new_h, new_w)


def make_blob(rgb_letterboxed: np.ndarray) -> np.ndarray:
    """Normalize and pack (H, W, 3) RGB uint8 into contiguous NCHW float32 tensor."""
    norm = (rgb_letterboxed.astype(np.float32) - MEAN) / STD
    return np.ascontiguousarray(norm.transpose(2, 0, 1)[None], dtype=np.float32)


def anchor_grid(stride: int, input_size: int = INPUT_SIZE) -> np.ndarray:
    """Anchor centers (N, 2) in input-image pixels for one FPN stride."""
    feat = input_size // stride
    xs = np.arange(feat, dtype=np.float32) * stride + 0.5 * (stride - 1)
    ys = np.arange(feat, dtype=np.float32) * stride + 0.5 * (stride - 1)
    xv, yv = np.meshgrid(xs, ys)
    return np.column_stack((xv.reshape(-1), yv.reshape(-1)))


def nms_boxes(boxes: np.ndarray, scores: np.ndarray, iou_threshold: float) -> list[int]:
    """Pure-NumPy greedy IoU NMS on (N, 4) xyxy boxes; returns kept indices."""
    if len(scores) == 0:
        return []
    order = np.argsort(scores)[::-1]
    x1 = boxes[:, 0]
    y1 = boxes[:, 1]
    x2 = boxes[:, 2]
    y2 = boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(x1[i], x1[rest])
        yy1 = np.maximum(y1[i], y1[rest])
        xx2 = np.minimum(x2[i], x2[rest])
        yy2 = np.minimum(y2[i], y2[rest])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        union = areas[i] + areas[rest] - inter
        iou = np.where(union > 0.0, inter / union, 0.0)
        order = rest[iou <= iou_threshold]
    return keep


def unletterbox_box(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    letterbox_scale: tuple[int, int, int, int],
) -> tuple[float, float, float, float] | None:
    """Map an xyxy box in letterboxed pixel coordinates to normalized [0, 1] full-frame box."""
    top, left, new_h, new_w = letterbox_scale
    if new_w <= 0 or new_h <= 0:
        return None
    if not all(math.isfinite(v) for v in (x1, y1, x2, y2)):
        return None
    nx1 = min(1.0, max(0.0, (x1 - left) / new_w))
    ny1 = min(1.0, max(0.0, (y1 - top) / new_h))
    nx2 = min(1.0, max(0.0, (x2 - left) / new_w))
    ny2 = min(1.0, max(0.0, (y2 - top) / new_h))
    if nx2 <= nx1 or ny2 <= ny1:
        return None
    return nx1, ny1, nx2, ny2


def decode_nanodet(
    outputs: Sequence[np.ndarray],
    letterbox_scale: tuple[int, int, int, int],
    thresholds: dict[str, float] | None = None,
    nms_threshold: float = 0.55,
    input_size: int = INPUT_SIZE,
    anchors_by_stride: dict[int, np.ndarray] | None = None,
) -> list[DetectedObject]:
    """Decode NanoDet-Plus ONNX output tensors into filtered, NMS'd desk objects.

    Matches classification (N, 80) and DFL regression (N, 32) tensors by shape rather
    than assuming getUnconnectedOutLayersNames() order, so Bookworm (OpenCV 4.6) and
    Trixie (OpenCV 4.8+) both decode identically.
    """
    thresh_map = dict(DEFAULT_THRESHOLDS)
    if thresholds:
        thresh_map.update(thresholds)

    cls_by_n: dict[int, np.ndarray] = {}
    reg_by_n: dict[int, np.ndarray] = {}
    for raw in outputs:
        arr = np.asarray(raw, dtype=np.float32)
        if arr.ndim == 3 and arr.shape[0] == 1:
            arr = arr[0]
        if arr.ndim != 2:
            continue
        n, c = arr.shape
        if c == NUM_CLASSES:
            cls_by_n[n] = arr
        elif c == REG_CHANNELS:
            reg_by_n[n] = arr
        elif c == NUM_CLASSES + REG_CHANNELS:
            cls_by_n[n] = arr[:, :NUM_CLASSES]
            reg_by_n[n] = arr[:, NUM_CLASSES:]

    boxes_by_label: dict[str, list[np.ndarray]] = {label: [] for label in TARGET_LABELS}
    scores_by_label: dict[str, list[np.ndarray]] = {label: [] for label in TARGET_LABELS}
    matched_levels = 0

    for stride in STRIDES:
        feat = input_size // stride
        n = feat * feat
        cls_score = cls_by_n.get(n)
        bbox_pred = reg_by_n.get(n)
        if cls_score is None or bbox_pred is None:
            continue
        matched_levels += 1
        anchors = (
            anchors_by_stride[stride]
            if anchors_by_stride is not None and stride in anchors_by_stride
            else anchor_grid(stride, input_size)
        )

        # Collect only anchors that exceed at least one target class threshold.
        per_class_hits: list[tuple[str, np.ndarray, np.ndarray]] = []
        active_indices: list[np.ndarray] = []
        for cid, label in COCO_TARGETS.items():
            thresh = thresh_map.get(label, 0.45)
            col = cls_score[:, cid]
            hits = np.flatnonzero(np.isfinite(col) & (col >= thresh))
            if hits.size > 0:
                per_class_hits.append((label, hits, col[hits]))
                active_indices.append(hits)

        if not active_indices:
            continue

        uniq = np.unique(np.concatenate(active_indices))
        # Numerically stable DFL softmax on only the few candidate anchors.
        logits = bbox_pred[uniq].reshape(-1, 4, REG_MAX + 1)
        logits = logits - np.max(logits, axis=2, keepdims=True)
        probs = np.exp(logits)
        probs /= np.sum(probs, axis=2, keepdims=True)
        dist = np.sum(probs * PROJECT, axis=2) * float(stride)

        pts = anchors[uniq]
        x1 = np.clip(pts[:, 0] - dist[:, 0], 0.0, float(input_size))
        y1 = np.clip(pts[:, 1] - dist[:, 1], 0.0, float(input_size))
        x2 = np.clip(pts[:, 0] + dist[:, 2], 0.0, float(input_size))
        y2 = np.clip(pts[:, 1] + dist[:, 3], 0.0, float(input_size))
        decoded = np.column_stack((x1, y1, x2, y2))

        for label, hits, sc in per_class_hits:
            pos = np.searchsorted(uniq, hits)
            boxes_by_label[label].append(decoded[pos])
            scores_by_label[label].append(sc)

    if matched_levels == 0:
        raise ValueError("NanoDet model returned unexpected output tensor shapes")

    results: list[DetectedObject] = []
    for label in TARGET_LABELS:
        if not boxes_by_label[label]:
            continue
        all_boxes = np.concatenate(boxes_by_label[label], axis=0)
        all_scores = np.concatenate(scores_by_label[label], axis=0)
        keep = nms_boxes(all_boxes, all_scores, nms_threshold)
        for idx in keep:
            bx = all_boxes[idx]
            norm = unletterbox_box(float(bx[0]), float(bx[1]), float(bx[2]), float(bx[3]), letterbox_scale)
            if norm is None:
                continue
            results.append(
                DetectedObject(
                    label=label,
                    score=float(all_scores[idx]),
                    x1=norm[0],
                    y1=norm[1],
                    x2=norm[2],
                    y2=norm[3],
                )
            )
    results.sort(key=lambda d: d.score, reverse=True)
    return results


class NanoDetDetector:
    """OpenCV DNN wrapper for NanoDet-Plus 416 ONNX (CPU, Bookworm 4.6 & Trixie 4.8+)."""

    def __init__(
        self,
        model_path: str,
        thresholds: dict[str, float] | None = None,
        nms_threshold: float = 0.55,
        threads: int = 2,
    ):
        try:
            import cv2
        except ImportError as e:
            raise RuntimeError("OpenCV isn't installed (sudo apt install python3-opencv).") from e

        path = Path(model_path).expanduser()
        if not path.exists():
            raise FileNotFoundError(
                f"{model_path} is missing (run sudo /opt/desk-presence/setup/get-objects.sh)"
            )

        try:
            cv2.setNumThreads(max(1, int(threads)))
            if hasattr(cv2, "setUseOptimized"):
                cv2.setUseOptimized(True)
        except Exception:
            pass

        self.cv2 = cv2
        self.thresholds = dict(DEFAULT_THRESHOLDS)
        if thresholds:
            self.thresholds.update(thresholds)
        self.nms_threshold = float(nms_threshold)
        self.anchors_by_stride = {s: anchor_grid(s, INPUT_SIZE) for s in STRIDES}

        try:
            net = cv2.dnn.readNetFromONNX(str(path))
            if hasattr(cv2.dnn, "DNN_BACKEND_OPENCV"):
                net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
            if hasattr(cv2.dnn, "DNN_TARGET_CPU"):
                net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
            self.net = net
            self.out_names = list(net.getUnconnectedOutLayersNames())
            # Self-test on one blank frame so incompatible OpenCV builds fail cleanly at startup.
            self.detect(np.zeros((INPUT_SIZE, INPUT_SIZE, 3), dtype=np.uint8))
        except Exception as e:
            raise RuntimeError(
                f"NanoDet model failed to load on OpenCV {getattr(cv2, '__version__', '?')}: {e}"
            ) from e

    def _resize(self, rgb: np.ndarray, new_w: int, new_h: int) -> np.ndarray:
        cv2 = self.cv2
        interp = cv2.INTER_AREA if (new_h < rgb.shape[0] or new_w < rgb.shape[1]) else cv2.INTER_LINEAR
        return cv2.resize(rgb, (new_w, new_h), interpolation=interp)

    def detect(self, bgr_image: np.ndarray) -> list[DetectedObject]:
        canvas, scale = letterbox(bgr_image, INPUT_SIZE, resize_fn=self._resize)
        blob = make_blob(canvas)
        self.net.setInput(blob)
        outputs = self.net.forward(self.out_names)
        return decode_nanodet(
            outputs,
            scale,
            thresholds=self.thresholds,
            nms_threshold=self.nms_threshold,
            input_size=INPUT_SIZE,
            anchors_by_stride=self.anchors_by_stride,
        )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="desk_presence.object_worker")
    parser.add_argument("model", help="path to NanoDet ONNX model")
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--nms", type=float, default=0.55)
    parser.add_argument("--thresholds", type=str, default="")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    try:
        args = _parse_args(argv)
    except SystemExit as e:
        return int(e.code) if isinstance(e.code, int) else 2

    # Reserve original fd 1 strictly for JSON protocol lines; redirect stray stdout to stderr.
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    out = os.fdopen(proto_fd, "w", encoding="utf-8", buffering=1)
    try:
        try:
            thresholds = dict(DEFAULT_THRESHOLDS)
            if args.thresholds:
                parsed = json.loads(args.thresholds)
                if isinstance(parsed, dict):
                    for k, v in parsed.items():
                        if k in TARGET_LABELS:
                            thresholds[k] = float(v)
            detector = NanoDetDetector(
                args.model,
                thresholds=thresholds,
                nms_threshold=args.nms,
                threads=args.threads,
            )
        except Exception as e:
            out.write(json.dumps({"error": f"{type(e).__name__}: {e}"}) + "\n")
            out.flush()
            return 1

        out.write(json.dumps({"ready": True}) + "\n")
        out.flush()

        inp = sys.stdin.buffer
        while True:
            try:
                got = read_frame(inp)
            except Exception as e:
                out.write(json.dumps({"error": f"{type(e).__name__}: {e}"}) + "\n")
                out.flush()
                return 1
            if got is None:
                return 0
            image, millis = got
            t0 = time.perf_counter()
            try:
                detections = detector.detect(image)
            except Exception as e:
                out.write(json.dumps({"warning": f"{type(e).__name__}: {e}"}) + "\n")
                detections = []
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            out.write(encode_objects(millis, detections, elapsed_ms) + "\n")
            out.flush()
    finally:
        out.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
