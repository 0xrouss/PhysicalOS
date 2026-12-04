"""Harder synthetic captures than the clean renders, to stress detection."""

import cv2
import numpy as np

from physical_os.markers import encode_jpeg, render_scene

D = "DICT_4X4_50"


def scene(marker_id, size=(640, 480), px=160):
    w, h = size
    return render_scene([(D, marker_id, (w // 2, h // 2), px)], size)


def tilted(img, amount=0.18):
    h, w = img.shape[:2]
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    d = amount * w
    dst = np.float32([[d, d * 0.4], [w - d * 0.3, 0], [w, h], [d * 0.6, h - d * 0.3]])
    return cv2.warpPerspective(img, cv2.getPerspectiveTransform(src, dst), (w, h), borderValue=(150, 150, 150))


def blurred(img, k=5):
    return cv2.GaussianBlur(img, (k, k), 0)


def dim(img, factor=0.45):
    return (img.astype(np.float32) * factor).astype(np.uint8)


def jpeg(img, quality=90):
    return encode_jpeg(img, quality)


def noise_jpeg(size=(640, 480), quality=100, seed=0):
    w, h = size
    rng = np.random.default_rng(seed)
    return encode_jpeg(rng.integers(0, 256, (h, w, 3), dtype=np.uint8), quality)
